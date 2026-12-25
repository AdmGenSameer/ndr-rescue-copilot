"""TDD tests for Task 8 background worker (polling, 1 reminder, voice escalation)."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import logging
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings, get_settings
from app.core.crypto import hash_phone, hash_tms_key
from app.models.schema import (
    Conversation,
    ConversationState,
    Message,
    RateLimitBucket,
    Shipment,
    TimelineEvent,
)
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from app.tms.rate_limiter import PostgresRateLimiter
from app.worker import _is_reminder_eligible, main, poll_once, run_timers_once
from tests.fake_tms import FakeTmsServer


def _make_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "DATA_ENCRYPTION_KEY": Fernet.generate_key().decode("ascii"),
        "REMINDER_AFTER_SECONDS": 1800,
        "VOICE_AFTER_SECONDS": 3600,
        "POLL_INTERVAL_SECONDS": 1,
        "TMS_RATE_LIMIT_RPM": 28,
        "TMS_API_KEY": "",
    }
    base.update(overrides)
    return Settings(**base)


def _make_committed_session_factory():
    """Create a NullPool engine/factory for worker tests that use independent sessions."""
    settings = get_settings()
    engine = create_async_engine(settings.DATABASE_URL, poolclass=NullPool)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


async def _cleanup_tenant(factory: async_sessionmaker[AsyncSession], tms_key_hash: str) -> None:
    async with factory() as session:
        await session.execute(delete(Shipment).where(Shipment.tms_key_hash == tms_key_hash))
        await session.execute(
            delete(RateLimitBucket).where(RateLimitBucket.tms_key_hash == tms_key_hash)
        )
        await session.commit()


async def _create_shipment_and_conv(
    factory: async_sessionmaker[AsyncSession],
    *,
    tms_key_hash: str,
    awb: str,
    state: str = ConversationState.AWAITING_REPLY.value,
    is_eval: bool = False,
    opted_out: bool = False,
    reminder_count: int = 0,
    next_reminder_at: datetime | None = None,
    next_voice_at: datetime | None = None,
    language: str = "en",
) -> tuple[UUID, UUID]:
    async with factory() as session:
        shipment = Shipment(
            tms_key_hash=tms_key_hash,
            awb=awb,
            ndr_id=f"NDR-{awb}",
            brand_name="boAt",
            reason_code="CUSTOMER_NOT_REACHABLE",
            attempt_no=1,
            payment_mode="COD",
            cod_amount=Decimal("1299.00"),
            customer_name_masked="A*** S***",
            customer_phone_hash=hash_phone(f"+9198{uuid4().int % 100_000_000:08d}"),
            city="Mumbai",
            pincode="400001",
            tms_status="open",
            source="eval" if is_eval else "poll",
        )
        session.add(shipment)
        await session.flush()

        conv = Conversation(
            shipment_id=shipment.id,
            tms_key_hash=tms_key_hash,
            awb=awb,
            state=state,
            channel="eval" if is_eval else "whatsapp_web",
            language=language,
            reminder_count=reminder_count,
            next_reminder_at=next_reminder_at,
            next_voice_at=next_voice_at,
            is_eval=is_eval,
            opted_out=opted_out,
        )
        session.add(conv)
        await session.commit()
        return shipment.id, conv.id


async def _noop_sleep(_: float) -> None:
    return None


async def test_poll_once_is_idempotent_across_reruns() -> None:
    """poll_once ingests open NDRs across pages once and returns 0 on rerun."""
    engine, factory = _make_committed_session_factory()
    api_key = f"dlv_worker_poll_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    settings = _make_settings(TMS_API_KEY=api_key)
    orchestrator = Orchestrator(settings)

    fake = FakeTmsServer(rpm_limit=60)
    fake.register_tenant(api_key)
    for idx in range(3):
        fake.seed_shipment(
            api_key,
            {
                "awb": f"AWB-WPOLL-{idx}-{uuid4().hex[:6]}",
                "ndr_id": f"NDR-WPOLL-{idx}-{uuid4().hex[:6]}",
                "brand_name": "boAt",
                "reason_code": "CUSTOMER_NOT_REACHABLE",
                "customer_name": f"Priya Sharma {idx}",
                "customer_phone": f"+91987654321{idx}",
                "address_line1": f"Flat {idx}, MG Road",
                "city": "Pune",
                "pincode": "411021",
                "status": "open",
            },
        )
    # Closed NDR should not be polled as open.
    fake.seed_shipment(
        api_key,
        {
            "awb": f"AWB-WPOLL-CLOSED-{uuid4().hex[:6]}",
            "ndr_id": f"NDR-WPOLL-CLOSED-{uuid4().hex[:6]}",
            "brand_name": "boAt",
            "reason_code": "ADDRESS_ISSUE",
            "status": "resolved",
        },
    )

    rate_limiter = PostgresRateLimiter(factory, rpm=60, burst=10.0, sleep=_noop_sleep)
    try:
        async with httpx.AsyncClient(
            transport=fake.transport(), base_url="http://fake-tms.test"
        ) as http_client:
            client = TmsClient(
                "http://fake-tms.test",
                api_key,
                rate_limiter,
                http_client=http_client,
                sleep=_noop_sleep,
            )
            first_count = await poll_once(factory, client, orchestrator)
            second_count = await poll_once(factory, client, orchestrator)

        assert first_count == 3
        assert second_count == 0

        async with factory() as session:
            ship_count = (
                await session.execute(
                    select(func.count(Shipment.id)).where(Shipment.tms_key_hash == tenant_hash)
                )
            ).scalar_one()
            convs = (
                await session.execute(
                    select(Conversation).where(Conversation.tms_key_hash == tenant_hash)
                )
            ).scalars().all()

        assert ship_count == 3
        assert len(convs) == 3
        for conv in convs:
            assert conv.is_eval is False
            assert conv.channel == "whatsapp_web"
            assert conv.state == ConversationState.AWAITING_REPLY.value
            assert conv.next_reminder_at is not None
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_poll_once_isolates_per_event_errors(caplog: pytest.LogCaptureFixture) -> None:
    """One failing NDR row must not roll back healthy siblings in the same poll batch."""
    engine, factory = _make_committed_session_factory()
    api_key = f"dlv_worker_err_{uuid4().hex[:10]}"
    tenant_hash = hash_tms_key(api_key)
    settings = _make_settings(TMS_API_KEY=api_key)
    orchestrator = Orchestrator(settings)

    bad_awb = f"AWB-BAD-{uuid4().hex[:6]}"
    good_awb = f"AWB-GOOD-{uuid4().hex[:6]}"
    fake = FakeTmsServer(rpm_limit=60)
    fake.register_tenant(api_key)
    fake.seed_shipment(
        api_key,
        {
            "awb": bad_awb,
            "ndr_id": f"NDR-{bad_awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_phone": "+919811112222",
            "status": "open",
        },
    )
    fake.seed_shipment(
        api_key,
        {
            "awb": good_awb,
            "ndr_id": f"NDR-{good_awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "customer_phone": "+919833334444",
            "status": "open",
        },
    )

    original_start = orchestrator.start_conversation

    async def flaky_start(session: AsyncSession, shipment: Shipment, **kwargs: Any):
        if shipment.awb == bad_awb:
            raise RuntimeError("boom secret phone +919811112222")
        return await original_start(session, shipment, **kwargs)

    rate_limiter = PostgresRateLimiter(factory, rpm=60, burst=10.0, sleep=_noop_sleep)
    try:
        with (
            caplog.at_level(logging.INFO),
            patch.object(orchestrator, "start_conversation", side_effect=flaky_start),
        ):
            async with httpx.AsyncClient(
                transport=fake.transport(), base_url="http://fake-tms.test"
            ) as http_client:
                client = TmsClient(
                    "http://fake-tms.test",
                    api_key,
                    rate_limiter,
                    http_client=http_client,
                    sleep=_noop_sleep,
                )
                count = await poll_once(factory, client, orchestrator)

        assert count == 1
        assert "+919811112222" not in caplog.text
        assert "boom secret" not in caplog.text

        async with factory() as session:
            convs = (
                await session.execute(
                    select(Conversation).where(Conversation.tms_key_hash == tenant_hash)
                )
            ).scalars().all()
        assert len(convs) == 1
        assert convs[0].awb == good_awb
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_run_timers_sends_exactly_one_reminder_then_escalates_to_voice() -> None:
    """run_timers_once sends 1 reminder, skips repeats, then escalates to VOICE_ESCALATED."""
    engine, factory = _make_committed_session_factory()
    tenant_hash = f"tw_{uuid4().hex[:13]}"
    t0 = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
    clock_state = {"now": t0}
    settings = _make_settings(REMINDER_AFTER_SECONDS=1800, VOICE_AFTER_SECONDS=3600)
    orchestrator = Orchestrator(settings, clock=lambda: clock_state["now"])

    try:
        _, conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=f"AWB-TIMER-{uuid4().hex[:6]}",
            state=ConversationState.AWAITING_REPLY.value,
            is_eval=False,
            opted_out=False,
            reminder_count=0,
            next_reminder_at=t0 - timedelta(seconds=10),
        )

        # Pass 1: due for reminder -> sends exactly 1 reminder.
        rem_1, voice_1 = await run_timers_once(factory, orchestrator, now_utc=t0)
        assert (rem_1, voice_1) == (1, 0)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.REMINDER_SENT.value
            assert conv.reminder_count == 1
            assert conv.next_reminder_at is None
            assert conv.next_voice_at == t0 + timedelta(seconds=3600)

        # Pass 1b: before next_voice_at -> no double reminder or early escalation.
        rem_mid, voice_mid = await run_timers_once(
            factory, orchestrator, now_utc=t0 + timedelta(seconds=1800)
        )
        assert (rem_mid, voice_mid) == (0, 0)

        # Pass 2: at next_voice_at -> escalates to VOICE_ESCALATED.
        t_voice = t0 + timedelta(seconds=3600)
        clock_state["now"] = t_voice
        rem_2, voice_2 = await run_timers_once(factory, orchestrator, now_utc=t_voice)
        assert (rem_2, voice_2) == (0, 1)

        # Pass 3: already escalated -> idempotent (0, 0), no second reminder.
        rem_3, voice_3 = await run_timers_once(
            factory, orchestrator, now_utc=t_voice + timedelta(hours=2)
        )
        assert (rem_3, voice_3) == (0, 0)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.VOICE_ESCALATED.value
            assert conv.reminder_count == 1
            assert conv.next_reminder_at is None
            assert conv.next_voice_at is None

            reminder_msgs = (
                await session.execute(
                    select(func.count(Message.id)).where(
                        Message.conversation_id == conv_id,
                        Message.direction == "outbound",
                    )
                )
            ).scalar_one()
            assert reminder_msgs == 1

            event_types = (
                await session.execute(
                    select(TimelineEvent.event_type)
                    .where(TimelineEvent.conversation_id == conv_id)
                    .order_by(TimelineEvent.created_at.asc())
                )
            ).scalars().all()
            assert event_types == ["reminder_sent", "voice_escalated"]
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_run_timers_strictly_skips_is_eval_opted_out_and_human_takeover() -> None:
    """is_eval, opted_out, HUMAN_TAKEOVER, and terminal rows must be untouched by timers."""
    engine, factory = _make_committed_session_factory()
    tenant_hash = f"ts_{uuid4().hex[:13]}"
    now = datetime(2026, 12, 25, 12, 0, 0, tzinfo=UTC)
    overdue = now - timedelta(hours=2)
    settings = _make_settings()
    orchestrator = Orchestrator(settings, clock=lambda: now)

    cases = [
        # Reminder-eligible shape except disqualified by flag/state
        ("eval_rem", ConversationState.AWAITING_REPLY.value, True, False, 0, overdue, None),
        ("optout_rem", ConversationState.AWAITING_REPLY.value, False, True, 0, overdue, None),
        ("takeover_rem", ConversationState.HUMAN_TAKEOVER.value, False, False, 0, overdue, None),
        ("resolved_rem", ConversationState.RESOLVED.value, False, False, 0, overdue, None),
        ("opted_state_rem", ConversationState.OPTED_OUT.value, False, False, 0, overdue, None),
        ("closed_rem", ConversationState.CLOSED_POLITE.value, False, False, 0, overdue, None),
        ("rto_rem", ConversationState.RTO_CONFIRMED.value, False, False, 0, overdue, None),
        ("voice_state_rem", ConversationState.VOICE_ESCALATED.value, False, False, 0, overdue, None),
        # Voice-eligible shape except disqualified by flag/state
        ("eval_voice", ConversationState.REMINDER_SENT.value, True, False, 1, None, overdue),
        ("optout_voice", ConversationState.REMINDER_SENT.value, False, True, 1, None, overdue),
        ("takeover_voice", ConversationState.HUMAN_TAKEOVER.value, False, False, 1, None, overdue),
        ("resolved_voice", ConversationState.RESOLVED.value, False, False, 1, None, overdue),
        ("closed_voice", ConversationState.CLOSED_POLITE.value, False, False, 1, None, overdue),
        ("rto_voice", ConversationState.RTO_CONFIRMED.value, False, False, 1, None, overdue),
    ]

    created: list[tuple[UUID, str, int, datetime | None, datetime | None]] = []
    try:
        for label, state, is_eval, opted_out, r_count, next_rem, next_voice in cases:
            _, conv_id = await _create_shipment_and_conv(
                factory,
                tms_key_hash=tenant_hash,
                awb=f"AWB-SKIP-{label}-{uuid4().hex[:5]}",
                state=state,
                is_eval=is_eval,
                opted_out=opted_out,
                reminder_count=r_count,
                next_reminder_at=next_rem,
                next_voice_at=next_voice,
            )
            created.append((conv_id, state, r_count, next_rem, next_voice))

        rem_sent, voice_esc = await run_timers_once(factory, orchestrator, now_utc=now)
        assert (rem_sent, voice_esc) == (0, 0)

        async with factory() as session:
            for conv_id, expected_state, expected_r_count, expected_rem, expected_voice in created:
                conv = await session.get(Conversation, conv_id)
                assert conv is not None
                assert conv.state == expected_state
                assert conv.reminder_count == expected_r_count
                assert conv.next_reminder_at == expected_rem
                assert conv.next_voice_at == expected_voice

                msg_count = (
                    await session.execute(
                        select(func.count(Message.id)).where(Message.conversation_id == conv_id)
                    )
                ).scalar_one()
                assert msg_count == 0
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_run_timers_does_not_double_transition_in_single_pass() -> None:
    """An unreminded row only moves to REMINDER_SENT in one pass even with far-future now_utc."""
    engine, factory = _make_committed_session_factory()
    tenant_hash = f"td_{uuid4().hex[:13]}"
    real_now = datetime.now(UTC)
    settings = _make_settings(REMINDER_AFTER_SECONDS=1800, VOICE_AFTER_SECONDS=3600)
    orchestrator = Orchestrator(settings, clock=lambda: real_now)

    try:
        _, conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=f"AWB-SINGLE-{uuid4().hex[:6]}",
            state=ConversationState.AWAITING_REPLY.value,
            is_eval=False,
            opted_out=False,
            reminder_count=0,
            next_reminder_at=real_now - timedelta(minutes=5),
        )

        # Even when now_utc is 3 hours ahead of orchestrator's clock, only reminder fires.
        rem_sent, voice_esc = await run_timers_once(
            factory, orchestrator, now_utc=real_now + timedelta(hours=3)
        )
        assert (rem_sent, voice_esc) == (1, 0)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.REMINDER_SENT.value
            assert conv.reminder_count == 1
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_run_timers_isolates_per_conversation_errors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One failing conversation in run_timers_once never stops sibling timers."""
    engine, factory = _make_committed_session_factory()
    tenant_hash = f"te_{uuid4().hex[:13]}"
    now = datetime(2026, 12, 25, 14, 0, 0, tzinfo=UTC)
    settings = _make_settings()
    orchestrator = Orchestrator(settings, clock=lambda: now)

    try:
        _, bad_conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=f"AWB-TERR-BAD-{uuid4().hex[:5]}",
            next_reminder_at=now - timedelta(minutes=1),
        )
        _, good_conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=f"AWB-TERR-GOOD-{uuid4().hex[:5]}",
            next_reminder_at=now - timedelta(minutes=1),
        )

        original_send = orchestrator.send_reminder

        async def flaky_send(session: AsyncSession, conv_id: UUID) -> list[str]:
            if conv_id == bad_conv_id:
                raise RuntimeError("secret pii ravi@example.com")
            return await original_send(session, conv_id)

        with (
            caplog.at_level(logging.INFO),
            patch.object(orchestrator, "send_reminder", side_effect=flaky_send),
        ):
            rem_sent, voice_esc = await run_timers_once(factory, orchestrator, now_utc=now)

        assert (rem_sent, voice_esc) == (1, 0)
        assert "ravi@example.com" not in caplog.text
        assert "secret pii" not in caplog.text

        async with factory() as session:
            bad = await session.get(Conversation, bad_conv_id)
            good = await session.get(Conversation, good_conv_id)
            assert bad is not None and bad.reminder_count == 0
            assert good is not None and good.reminder_count == 1
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_main_skips_polling_when_tms_key_unset_and_shuts_down_cleanly(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """main() warns and skips polling when TMS_API_KEY is unset, runs timers, and exits cleanly."""
    settings = _make_settings(TMS_API_KEY="", POLL_INTERVAL_SECONDS=1)
    mock_run_timers = AsyncMock(return_value=(0, 0))
    mock_poll = AsyncMock(return_value=0)

    async def trigger_shutdown(_stop_event: asyncio.Event, _timeout: float) -> bool:
        return True

    with (
        caplog.at_level(logging.INFO),
        patch("app.worker.configure_logging"),
        patch("app.worker.get_settings", return_value=settings),
        patch("app.worker.get_session_factory", return_value=AsyncMock()),
        patch("app.worker.poll_once", mock_poll),
        patch("app.worker.run_timers_once", mock_run_timers),
        patch("app.worker._wait_for_shutdown", side_effect=trigger_shutdown),
    ):
        await main()

    mock_poll.assert_not_awaited()
    mock_run_timers.assert_awaited_once()
    assert "tms_api_key_unset" in caplog.text


async def test_run_timers_skips_reminder_when_timestamp_pushed_forward_before_lock() -> None:
    """Re-checking next_reminder_at under FOR UPDATE skips rows updated after snapshot."""
    engine, factory = _make_committed_session_factory()
    tenant_hash = f"tr_{uuid4().hex[:13]}"
    now = datetime(2026, 12, 25, 15, 0, 0, tzinfo=UTC)
    pushed_forward = now + timedelta(minutes=30)
    settings = _make_settings()
    orchestrator = Orchestrator(settings, clock=lambda: now)

    try:
        _, conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=f"AWB-TOCTOU-{uuid4().hex[:6]}",
            state=ConversationState.AWAITING_REPLY.value,
            is_eval=False,
            opted_out=False,
            reminder_count=0,
            next_reminder_at=now - timedelta(minutes=2),
        )

        async def push_timestamp_then_check(
            session: AsyncSession, cid: UUID, check_now: datetime
        ) -> bool:
            # Simulate a customer reply committing a new next_reminder_at after snapshot.
            async with factory() as concurrent_session:
                conv = await concurrent_session.get(Conversation, cid)
                assert conv is not None
                conv.next_reminder_at = pushed_forward
                await concurrent_session.commit()
            return await _is_reminder_eligible(session, cid, check_now)

        with patch("app.worker._is_reminder_eligible", side_effect=push_timestamp_then_check):
            rem_sent, voice_esc = await run_timers_once(factory, orchestrator, now_utc=now)

        assert (rem_sent, voice_esc) == (0, 0)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.AWAITING_REPLY.value
            assert conv.reminder_count == 0
            assert conv.next_reminder_at == pushed_forward

            msg_count = (
                await session.execute(
                    select(func.count(Message.id)).where(Message.conversation_id == conv_id)
                )
            ).scalar_one()
            assert msg_count == 0
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()
