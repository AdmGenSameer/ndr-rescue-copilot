"""Background worker: TMS NDR polling, single silence reminder, and voice escalation."""

import asyncio
from datetime import UTC, datetime
import logging
import signal
import time
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.webhook_routes import ingest_shipment_from_ndr
from app.core.config import get_settings
from app.core.db import get_session_factory
from app.core.logging import configure_logging
from app.models.schema import Conversation, ConversationState
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient, TmsError
from app.tms.rate_limiter import PostgresRateLimiter

logger = logging.getLogger(__name__)

_SKIP_TIMER_STATES = (
    ConversationState.HUMAN_TAKEOVER.value,
    ConversationState.OPTED_OUT.value,
    ConversationState.CLOSED_POLITE.value,
    ConversationState.RESOLVED.value,
    ConversationState.RTO_CONFIRMED.value,
    ConversationState.VOICE_ESCALATED.value,
)


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def poll_once(
    session_factory: async_sessionmaker[AsyncSession],
    client: TmsClient,
    orchestrator: Orchestrator,
) -> int:
    """Poll all open NDR pages once, ingest new shipments, and start conversations.

    Returns the count of newly ingested NDR shipments (deduping prior polls and webhooks).
    Each event executes in its own session so a single bad row never rolls back the batch.
    """
    started = time.perf_counter()
    tms_key_hash = client.tms_key_hash
    tms_api_key = getattr(client, "_api_key", None) or None
    encryption_key = orchestrator.settings.DATA_ENCRYPTION_KEY

    events = await client.list_open_ndrs(per_page=50)
    ingested_count = 0
    error_count = 0

    for event in events:
        async with session_factory() as session:
            try:
                shipment, created = await ingest_shipment_from_ndr(
                    session,
                    event,
                    tms_key_hash,
                    source="poll",
                    encryption_key=encryption_key,
                    tms_api_key=tms_api_key,
                )
                if not created:
                    await session.commit()
                    continue

                await session.flush()
                await orchestrator.start_conversation(
                    session,
                    shipment,
                    channel="whatsapp_web",
                    is_eval=False,
                )
                ingested_count += 1
            except Exception as exc:
                await session.rollback()
                error_count += 1
                logger.warning(
                    "worker_poll_event_error tms_key_hash=%s awb=%s ndr_id=%s error_type=%s",
                    tms_key_hash,
                    event.awb,
                    event.ndr_id,
                    type(exc).__name__,
                )

    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    logger.info(
        "worker_poll_completed tms_key_hash=%s fetched_count=%d ingested_count=%d error_count=%d duration_ms=%s",
        tms_key_hash,
        len(events),
        ingested_count,
        error_count,
        duration_ms,
    )
    return ingested_count


async def _is_reminder_eligible(session: AsyncSession, conv_id: UUID, now: datetime) -> bool:
    row = (
        await session.execute(
            select(
                Conversation.is_eval,
                Conversation.opted_out,
                Conversation.state,
                Conversation.reminder_count,
                Conversation.next_reminder_at,
            )
            .where(Conversation.id == conv_id)
            .with_for_update()
        )
    ).one_or_none()
    if row is None:
        return False
    is_eval, opted_out, state, reminder_count, next_reminder_at = row
    return (
        (not is_eval)
        and (not opted_out)
        and (state not in _SKIP_TIMER_STATES)
        and (reminder_count == 0)
        and (next_reminder_at is not None)
        and (_ensure_utc(next_reminder_at) <= now)
    )


async def _is_voice_eligible(session: AsyncSession, conv_id: UUID, now: datetime) -> bool:
    row = (
        await session.execute(
            select(
                Conversation.is_eval,
                Conversation.opted_out,
                Conversation.state,
                Conversation.reminder_count,
                Conversation.next_voice_at,
            )
            .where(Conversation.id == conv_id)
            .with_for_update()
        )
    ).one_or_none()
    if row is None:
        return False
    is_eval, opted_out, state, reminder_count, next_voice_at = row
    return (
        (not is_eval)
        and (not opted_out)
        and (state == ConversationState.REMINDER_SENT.value)
        and (reminder_count == 1)
        and (next_voice_at is not None)
        and (_ensure_utc(next_voice_at) <= now)
    )


async def run_timers_once(
    session_factory: async_sessionmaker[AsyncSession],
    orchestrator: Orchestrator,
    now_utc: datetime | None = None,
) -> tuple[int, int]:
    """Process due single-reminder and voice-escalation timers for non-eval conversations.

    Strictly skips ``is_eval=True``, ``opted_out=True``, ``HUMAN_TAKEOVER``, and
    terminal states. Snapshots due IDs upfront so a single tick advances each
    conversation by at most one stage. Returns ``(reminders_sent, voice_escalated)``.
    """
    started = time.perf_counter()
    now = _ensure_utc(now_utc) if now_utc is not None else datetime.now(UTC)

    async with session_factory() as session:
        reminder_ids = list(
            (
                await session.execute(
                    select(Conversation.id)
                    .where(
                        Conversation.is_eval.is_(False),
                        Conversation.opted_out.is_(False),
                        Conversation.state.not_in(_SKIP_TIMER_STATES),
                        Conversation.reminder_count == 0,
                        Conversation.next_reminder_at.is_not(None),
                        Conversation.next_reminder_at <= now,
                    )
                    .order_by(Conversation.next_reminder_at.asc(), Conversation.id.asc())
                )
            )
            .scalars()
            .all()
        )
        voice_ids = list(
            (
                await session.execute(
                    select(Conversation.id)
                    .where(
                        Conversation.is_eval.is_(False),
                        Conversation.opted_out.is_(False),
                        Conversation.state.not_in(_SKIP_TIMER_STATES),
                        Conversation.state == ConversationState.REMINDER_SENT.value,
                        Conversation.reminder_count == 1,
                        Conversation.next_voice_at.is_not(None),
                        Conversation.next_voice_at <= now,
                    )
                    .order_by(Conversation.next_voice_at.asc(), Conversation.id.asc())
                )
            )
            .scalars()
            .all()
        )

    reminders_sent = 0
    voice_escalated = 0
    error_count = 0

    for conv_id in reminder_ids:
        async with session_factory() as session:
            try:
                if not await _is_reminder_eligible(session, conv_id, now):
                    await session.rollback()
                    continue
                messages = await orchestrator.send_reminder(session, conv_id)
                if messages:
                    reminders_sent += 1
            except Exception as exc:
                await session.rollback()
                error_count += 1
                logger.warning(
                    "worker_reminder_error conv_id=%s error_type=%s",
                    conv_id,
                    type(exc).__name__,
                )

    for conv_id in voice_ids:
        async with session_factory() as session:
            try:
                if not await _is_voice_eligible(session, conv_id, now):
                    await session.rollback()
                    continue
                await orchestrator.escalate_to_voice(session, conv_id)
                updated_state = (
                    await session.execute(
                        select(Conversation.state).where(Conversation.id == conv_id)
                    )
                ).scalar_one_or_none()
                if updated_state == ConversationState.VOICE_ESCALATED.value:
                    voice_escalated += 1
            except Exception as exc:
                await session.rollback()
                error_count += 1
                logger.warning(
                    "worker_voice_escalation_error conv_id=%s error_type=%s",
                    conv_id,
                    type(exc).__name__,
                )

    duration_ms = round((time.perf_counter() - started) * 1000, 1)
    logger.info(
        "worker_timers_completed now_utc=%s reminder_due=%d reminders_sent=%d voice_due=%d voice_escalated=%d error_count=%d duration_ms=%s",
        now.isoformat(),
        len(reminder_ids),
        reminders_sent,
        len(voice_ids),
        voice_escalated,
        error_count,
        duration_ms,
    )
    return reminders_sent, voice_escalated


async def _wait_for_shutdown(stop_event: asyncio.Event, timeout_seconds: float) -> bool:
    """Sleep up to ``timeout_seconds``, returning ``True`` immediately on shutdown."""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=timeout_seconds)
        return True
    except TimeoutError:
        return stop_event.is_set()


async def main() -> None:
    """Run polling and reminder/voice timer loops until SIGINT or SIGTERM."""
    configure_logging()
    settings = get_settings()
    session_factory = get_session_factory()
    rate_limiter = PostgresRateLimiter(session_factory, rpm=settings.TMS_RATE_LIMIT_RPM)
    orchestrator = Orchestrator(settings)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    client: TmsClient | None = None
    tms_api_key = settings.TMS_API_KEY.strip()
    if tms_api_key:
        client = TmsClient(settings.TMS_BASE_URL, tms_api_key, rate_limiter)
    else:
        logger.warning("worker_polling_disabled reason=tms_api_key_unset")

    interval_seconds = max(1, settings.POLL_INTERVAL_SECONDS)
    logger.info(
        "worker_started poll_interval_s=%d rate_limit_rpm=%d tms_key_hash=%s",
        interval_seconds,
        settings.TMS_RATE_LIMIT_RPM,
        client.tms_key_hash if client is not None else "none",
    )

    try:
        while not stop_event.is_set():
            if client is not None:
                try:
                    await poll_once(session_factory, client, orchestrator)
                except TmsError as exc:
                    logger.warning(
                        "worker_poll_tms_error tms_key_hash=%s error_type=%s status_code=%s",
                        client.tms_key_hash,
                        type(exc).__name__,
                        exc.status_code,
                    )
                except Exception as exc:
                    logger.error(
                        "worker_poll_unexpected_error tms_key_hash=%s error_type=%s",
                        client.tms_key_hash,
                        type(exc).__name__,
                    )

            try:
                await run_timers_once(session_factory, orchestrator)
            except Exception as exc:
                logger.error(
                    "worker_timers_unexpected_error error_type=%s",
                    type(exc).__name__,
                )

            if await _wait_for_shutdown(stop_event, interval_seconds):
                break
    finally:
        if client is not None:
            await client.aclose()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
