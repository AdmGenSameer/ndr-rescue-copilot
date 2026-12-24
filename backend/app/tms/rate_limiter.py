"""PostgreSQL-backed shared token bucket rate limiter for TMS API keys."""

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.schema import RateLimitBucket

logger = logging.getLogger(__name__)

_TOKEN_EPSILON = 1e-9


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def parse_retry_after(
    header_value: str | None,
    *,
    now: datetime | None = None,
) -> float | None:
    """Parse an HTTP Retry-After header (numeric seconds or HTTP-date).

    Returns a non-negative finite delay in seconds, or ``None`` if absent/invalid.
    """
    if header_value is None:
        return None
    raw = header_value.strip()
    if not raw:
        return None

    try:
        seconds = float(raw)
    except ValueError:
        seconds = math.nan

    if math.isfinite(seconds):
        return seconds if seconds >= 0.0 else None

    try:
        retry_at = parsedate_to_datetime(raw)
    except (TypeError, ValueError, OverflowError):
        return None

    current = _ensure_utc(now) if now is not None else _utcnow()
    delta = (_ensure_utc(retry_at) - current).total_seconds()
    return max(0.0, delta)


class PostgresRateLimiter:
    """Shared per-tenant token bucket coordinated via PostgreSQL row locks.

    Multiple ``api`` and ``worker`` processes share ``rate_limit_buckets`` keyed
    by ``tms_key_hash`` so combined TMS traffic stays within the configured RPM.
    Row locks are always released before sleeping so concurrent callers never
    block Postgres connections while waiting for refill or ``backoff_until``.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        rpm: int = 28,
        *,
        burst: float | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if rpm <= 0:
            raise ValueError("rpm must be positive")
        # Default burst=1.0 enforces strict pacing so <= rpm requests occur in any 60s window.
        capacity = float(burst) if burst is not None else 1.0
        if capacity < 1.0:
            raise ValueError("burst capacity must be at least 1.0")

        self._session_factory = session_factory
        self.rpm = rpm
        self.refill_rate = rpm / 60.0
        self.capacity = capacity
        self._clock = clock or _utcnow
        self._sleep = sleep or asyncio.sleep

    async def acquire(self, tms_key_hash: str) -> None:
        """Consume one token for ``tms_key_hash``, waiting for backoff/refill if needed."""
        while True:
            wait_seconds = 0.0
            reason = ""

            async with self._session_factory() as session:
                now = _ensure_utc(self._clock())

                # Safe concurrent bucket initialization without losing existing state.
                await session.execute(
                    insert(RateLimitBucket)
                    .values(
                        tms_key_hash=tms_key_hash,
                        tokens=self.capacity,
                        refill_at=now,
                        backoff_until=None,
                    )
                    .on_conflict_do_nothing(index_elements=[RateLimitBucket.tms_key_hash])
                )

                bucket = (
                    await session.execute(
                        select(RateLimitBucket)
                        .where(RateLimitBucket.tms_key_hash == tms_key_hash)
                        .with_for_update()
                    )
                ).scalar_one()

                now = _ensure_utc(self._clock())

                if bucket.backoff_until is not None:
                    backoff_until = _ensure_utc(bucket.backoff_until)
                    if backoff_until > now:
                        wait_seconds = (backoff_until - now).total_seconds()
                        reason = "backoff"
                        await session.commit()
                    else:
                        bucket.backoff_until = None

                if wait_seconds == 0.0:
                    refill_at = _ensure_utc(bucket.refill_at)
                    elapsed = max(0.0, (now - refill_at).total_seconds())
                    tokens = min(self.capacity, bucket.tokens + elapsed * self.refill_rate)

                    if tokens >= 1.0 - _TOKEN_EPSILON:
                        bucket.tokens = max(0.0, tokens - 1.0)
                        bucket.refill_at = now
                        await session.commit()
                        return

                    # Ceil to microsecond resolution so Postgres TIMESTAMPTZ / timedelta
                    # never rounds wait_seconds down into a spin loop.
                    wait_seconds = math.ceil(((1.0 - tokens) / self.refill_rate) * 1_000_000) / 1_000_000
                    reason = "refill"
                    bucket.tokens = tokens
                    bucket.refill_at = now
                    await session.commit()

            logger.debug(
                "tms_rate_limit_wait",
                extra={
                    "tms_key_hash": tms_key_hash,
                    "reason": reason,
                    "wait_seconds": round(wait_seconds, 4),
                },
            )
            await self._sleep(wait_seconds)

    async def set_backoff(self, tms_key_hash: str, retry_after_seconds: float) -> None:
        """Advance shared ``backoff_until`` for ``tms_key_hash`` without shortening it."""
        if not math.isfinite(retry_after_seconds) or retry_after_seconds <= 0.0:
            return

        now = _ensure_utc(self._clock())
        target = now + timedelta(seconds=retry_after_seconds)

        async with self._session_factory() as session:
            stmt = (
                insert(RateLimitBucket)
                .values(
                    tms_key_hash=tms_key_hash,
                    tokens=self.capacity,
                    refill_at=now,
                    backoff_until=target,
                )
                .on_conflict_do_update(
                    index_elements=[RateLimitBucket.tms_key_hash],
                    set_={
                        "backoff_until": func.greatest(
                            func.coalesce(RateLimitBucket.backoff_until, target),
                            target,
                        )
                    },
                )
            )
            await session.execute(stmt)
            await session.commit()

        logger.info(
            "tms_rate_limit_backoff_set",
            extra={
                "tms_key_hash": tms_key_hash,
                "retry_after_seconds": round(retry_after_seconds, 4),
            },
        )
