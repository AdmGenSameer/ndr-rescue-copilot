"""Background worker: TMS NDR polling, single silence reminder, and voice escalation."""

import asyncio
from datetime import UTC, datetime
import logging
import signal
import time
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.api.webhook_routes import ingest_shipment_from_ndr, webhook_path_token
from app.core.config import Settings, get_settings
from app.core.db import get_session_factory
from app.core.logging import configure_logging
from app.messaging.outbound import deliver_pending
from app.messaging.providers import (
    ingest_channel,
    register_telegram_webhook,
    telegram_enabled,
)
from app.models.schema import Conversation, ConversationState, Shipment
from app.services.ingest_limits import INACTIVE_STATES, count_open_conversations
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient, TmsError
from app.tms.feed import NdrFeedPoller, build_feed_poller
from app.tms.rate_limiter import PostgresRateLimiter
from app.tms.schemas import TmsNdrEvent

logger = logging.getLogger(__name__)

_SKIP_TIMER_STATES = INACTIVE_STATES
_MIN_WEBHOOK_SECRET_LENGTH = 16


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


async def _known_ndr_ids(
    session_factory: async_sessionmaker[AsyncSession],
    tms_key_hash: str,
    events: list[TmsNdrEvent],
) -> set[str]:
    """Return the ndr_ids that already have a shipment row, matching on ndr_id or awb."""
    async with session_factory() as session:
        rows = (
            await session.execute(
                select(Shipment.ndr_id, Shipment.awb).where(
                    Shipment.tms_key_hash == tms_key_hash,
                    or_(
                        Shipment.ndr_id.in_([event.ndr_id for event in events]),
                        Shipment.awb.in_([event.awb for event in events]),
                    ),
                )
            )
        ).all()
    ndr_ids = {row.ndr_id for row in rows}
    awbs = {row.awb for row in rows}
    return {e.ndr_id for e in events if e.ndr_id in ndr_ids or e.awb in awbs}


async def register_webhook_once(client: TmsClient, settings: Settings) -> bool:
    """Subscribe to TMS ``ndr.created`` events when ``TMS_WEBHOOK_PUBLIC_URL`` is set.

    Returns False only when it is worth trying again. Repeating a registration is safe:
    the TMS accepts the same URL twice and deliveries are deduplicated by NDR.
    """
    base_url = settings.TMS_WEBHOOK_PUBLIC_URL.strip().rstrip("/")
    if not base_url:
        return True
    secret = settings.TMS_WEBHOOK_SECRET.strip()
    if not base_url.startswith("https://") or len(secret) < _MIN_WEBHOOK_SECRET_LENGTH:
        logger.error(
            "worker_webhook_not_registered reason=needs_https_url_and_secret_of_%d_chars",
            _MIN_WEBHOOK_SECRET_LENGTH,
        )
        return True
    try:
        await client.register_webhook(f"{base_url}/api/webhooks/tms/{webhook_path_token(secret)}")
    except TmsError as exc:
        logger.warning(
            "worker_webhook_registration_failed error_type=%s status_code=%s",
            type(exc).__name__,
            exc.status_code,
        )
        return False
    logger.info("worker_webhook_registered tms_key_hash=%s", client.tms_key_hash)
    return True


async def register_telegram_once(settings: Settings) -> bool:
    """Point the Telegram bot at this server. Returns False when it should be tried again."""
    if not telegram_enabled(settings):
        return True
    result = await register_telegram_webhook(settings)
    if result.status == "sent":
        logger.info("worker_telegram_webhook_registered")
        return True
    logger.warning(
        "worker_telegram_webhook_failed status=%s error_code=%s", result.status, result.error_code
    )
    return False


async def poll_once(
    session_factory: async_sessionmaker[AsyncSession],
    client: TmsClient,
    orchestrator: Orchestrator,
    poller: NdrFeedPoller | None = None,
) -> int:
    """Read a few feed pages, then open conversations for the newest unseen NDRs.

    Opens at most ``MAX_NEW_CONVERSATIONS_PER_CYCLE``, and none beyond
    ``MAX_OPEN_CONVERSATIONS``. NDRs over the cap stay in ``poller.held`` with no shipment
    row, so a later cycle can still open them. Returns the number of conversations opened.
    Each event runs in its own session so one bad row never rolls back the others.
    """
    started = time.perf_counter()
    settings = orchestrator.settings
    tms_key_hash = client.tms_key_hash
    tms_api_key = getattr(client, "_api_key", None) or None
    poller = poller or build_feed_poller(client, settings)

    async def known_ids(events: list[TmsNdrEvent]) -> set[str]:
        return await _known_ndr_ids(session_factory, tms_key_hash, events)

    pages_read = 0
    try:
        pages_read = await poller.read_cycle(known_ids)
    except TmsError as exc:
        # NDRs already held can still be opened while the feed is down.
        logger.warning(
            "worker_poll_tms_error tms_key_hash=%s error_type=%s status_code=%s",
            tms_key_hash,
            type(exc).__name__,
            exc.status_code,
        )

    async with session_factory() as session:
        open_count = await count_open_conversations(session, tms_key_hash, settings)
    slots = max(
        0,
        min(
            settings.MAX_NEW_CONVERSATIONS_PER_CYCLE,
            settings.MAX_OPEN_CONVERSATIONS - open_count,
        ),
    )

    ingested_count = 0
    error_count = 0
    for event in poller.newest_first():
        if ingested_count + error_count >= slots:
            break
        async with session_factory() as session:
            try:
                shipment, created = await ingest_shipment_from_ndr(
                    session,
                    event,
                    tms_key_hash,
                    source="poll",
                    encryption_key=settings.DATA_ENCRYPTION_KEY,
                    tms_api_key=tms_api_key,
                )
                if not created:
                    await session.commit()
                    poller.release(event.ndr_id)
                    continue

                await session.flush()
                await orchestrator.start_conversation(
                    session,
                    shipment,
                    channel=ingest_channel(settings, shipment),
                    is_eval=False,
                )
                poller.release(event.ndr_id)
                ingested_count += 1
            except Exception as exc:
                await session.rollback()
                poller.record_failure(event.ndr_id)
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
        "worker_poll_completed tms_key_hash=%s pages_read=%d ingested_count=%d held_back=%d open_before=%d open_cap=%d cycle_cap=%d error_count=%d duration_ms=%s",
        tms_key_hash,
        pages_read,
        ingested_count,
        len(poller.held),
        open_count,
        settings.MAX_OPEN_CONVERSATIONS,
        settings.MAX_NEW_CONVERSATIONS_PER_CYCLE,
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
        and (state not in _SKIP_TIMER_STATES)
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
    poller: NdrFeedPoller | None = None
    tms_api_key = settings.TMS_API_KEY.strip()
    if tms_api_key:
        client = TmsClient(settings.TMS_BASE_URL, tms_api_key, rate_limiter)
        poller = build_feed_poller(
            client, settings, wait=lambda seconds: _wait_for_shutdown(stop_event, seconds)
        )
    else:
        logger.warning("worker_polling_disabled reason=tms_api_key_unset")

    interval_seconds = max(1, settings.POLL_INTERVAL_SECONDS)
    logger.info(
        "worker_started poll_interval_s=%d rate_limit_rpm=%d tms_key_hash=%s",
        interval_seconds,
        settings.TMS_RATE_LIMIT_RPM,
        client.tms_key_hash if client is not None else "none",
    )

    webhook_settled = False
    telegram_settled = False
    try:
        while not stop_event.is_set():
            cycle_started = time.monotonic()
            if client is not None:
                try:
                    if not webhook_settled:
                        webhook_settled = await register_webhook_once(client, settings)
                    await poll_once(session_factory, client, orchestrator, poller)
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

            try:
                if not telegram_settled:
                    telegram_settled = await register_telegram_once(settings)
                await deliver_pending(session_factory, settings)
            except Exception as exc:
                logger.error(
                    "worker_messaging_unexpected_error error_type=%s", type(exc).__name__
                )

            # Paced page reads take part of the interval, so wait only for the rest.
            remaining = max(1.0, interval_seconds - (time.monotonic() - cycle_started))
            if await _wait_for_shutdown(stop_event, remaining):
                break
    finally:
        if client is not None:
            await client.aclose()
        logger.info("worker_stopped")


if __name__ == "__main__":
    asyncio.run(main())
