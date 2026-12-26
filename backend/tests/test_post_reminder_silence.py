"""Regression test: a customer who replies after the 1 reminder and then goes quiet reaches voice."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import hash_tms_key
from app.models.schema import (
    Conversation,
    ConversationState,
    Message,
    TimelineEvent,
)
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.client import TmsClient
from app.tms.rate_limiter import PostgresRateLimiter
from app.worker import run_timers_once
from tests.fake_tms import FakeTmsServer
from tests.test_perk_questions import _turn
from tests.test_worker import _cleanup_tenant, _create_shipment_and_conv, _make_committed_session_factory, _make_settings

pytestmark = pytest.mark.asyncio


async def test_reply_after_one_reminder_then_silence_escalates_to_voice() -> None:
    """Replying after reminder #1 and then going silent must re-arm next_voice_at and escalate."""
    engine, factory = _make_committed_session_factory()
    api_key = f"dlv_postrem_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-PR-{uuid4().hex[:6].upper()}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411021",
            "status": "open",
        },
    )

    t0 = datetime(2026, 12, 26, 8, 0, 0, tzinfo=UTC)
    clock_state = {"now": t0}
    settings = _make_settings(REMINDER_AFTER_SECONDS=1800, VOICE_AFTER_SECONDS=3600)
    orchestrator = Orchestrator(settings, clock=lambda: clock_state["now"])

    try:
        async with factory() as session:
            await seed_default_brands(session)
            await session.commit()

        _, conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=awb,
            state=ConversationState.AWAITING_REPLY.value,
            is_eval=False,
            opted_out=False,
            reminder_count=0,
            next_reminder_at=t0 - timedelta(seconds=10),
        )

        # 1. Worker sends the single reminder.
        rem_1, voice_1 = await run_timers_once(factory, orchestrator, now_utc=t0)
        assert (rem_1, voice_1) == (1, 0)

        # 2. Customer replies 10 minutes later with a clarifying message (not yet resolved).
        t_reply = t0 + timedelta(seconds=600)
        clock_state["now"] = t_reply
        limiter = PostgresRateLimiter(factory, rpm=60)
        async with httpx.AsyncClient(
            transport=fake_tms.transport(), base_url="http://fake-tms.local"
        ) as http_client:
            tms_client = TmsClient(
                base_url="http://fake-tms.local",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
            )
            async with factory() as session:
                await orchestrator.handle_customer_message(
                    session,
                    conv_id,
                    "Wait, which item is this?",
                    tms_client,
                    model_override=_turn("clarify", "This is your boAt order."),
                )

        # After replying with reminder_count == 1, next_reminder_at stays None and next_voice_at is armed.
        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.AWAITING_REPLY.value
            assert conv.reminder_count == 1
            assert conv.next_reminder_at is None
            assert conv.next_voice_at == t_reply + timedelta(seconds=3600)

        # 3. Before next_voice_at -> no escalation yet.
        assert await run_timers_once(
            factory, orchestrator, now_utc=t_reply + timedelta(seconds=1800)
        ) == (0, 0)

        # 4. At next_voice_at -> escalates to VOICE_ESCALATED with zero extra reminders.
        t_voice = t_reply + timedelta(seconds=3600)
        clock_state["now"] = t_voice
        rem_2, voice_2 = await run_timers_once(factory, orchestrator, now_utc=t_voice)
        assert (rem_2, voice_2) == (0, 1)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.VOICE_ESCALATED.value
            assert conv.reminder_count == 1
            assert conv.next_reminder_at is None
            assert conv.next_voice_at is None

            event_types = (
                await session.execute(
                    select(TimelineEvent.event_type)
                    .where(TimelineEvent.conversation_id == conv_id)
                    .order_by(TimelineEvent.created_at.asc())
                )
            ).scalars().all()
            assert "reminder_sent" in event_types
            assert "voice_escalated" in event_types
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()


async def test_reply_after_reminder_then_resolve_does_not_arm_voice_timer() -> None:
    """Confirming a booking after reminder #1 leaves both timers None."""
    engine, factory = _make_committed_session_factory()
    api_key = f"dlv_postrem_res_{uuid4().hex[:8]}"
    tenant_hash = hash_tms_key(api_key)
    awb = f"AWB-PRR-{uuid4().hex[:6].upper()}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411021",
            "status": "open",
        },
    )

    t0 = datetime(2026, 12, 26, 8, 0, 0, tzinfo=UTC)
    clock_state = {"now": t0}
    settings = _make_settings(REMINDER_AFTER_SECONDS=1800, VOICE_AFTER_SECONDS=3600)
    orchestrator = Orchestrator(settings, clock=lambda: clock_state["now"])

    try:
        async with factory() as session:
            await seed_default_brands(session)
            await session.commit()

        _, conv_id = await _create_shipment_and_conv(
            factory,
            tms_key_hash=tenant_hash,
            awb=awb,
            state=ConversationState.REMINDER_SENT.value,
            is_eval=False,
            opted_out=False,
            reminder_count=1,
            next_reminder_at=None,
            next_voice_at=t0 + timedelta(seconds=3600),
        )
        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            conv.state = ConversationState.REMINDER_SENT.value
            conv.pending_action = {"action": "reattempt", "date": "2026-12-28", "slot": "morning", "note": ""}
            await session.commit()

        limiter = PostgresRateLimiter(factory, rpm=60)
        async with httpx.AsyncClient(
            transport=fake_tms.transport(), base_url="http://fake-tms.local"
        ) as http_client:
            tms_client = TmsClient(
                base_url="http://fake-tms.local",
                api_key=api_key,
                rate_limiter=limiter,
                http_client=http_client,
            )
            async with factory() as session:
                await orchestrator.handle_customer_message(session, conv_id, "Yes", tms_client)

        async with factory() as session:
            conv = await session.get(Conversation, conv_id)
            assert conv is not None
            assert conv.state == ConversationState.RESOLVED.value
            assert conv.next_reminder_at is None
            assert conv.next_voice_at is None
    finally:
        await _cleanup_tenant(factory, tenant_hash)
        await engine.dispose()
