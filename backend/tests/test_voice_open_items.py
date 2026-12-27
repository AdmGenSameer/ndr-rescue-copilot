"""Regression tests for voice pincode outage, return check, queued 'also', and STOP preserving rescue."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.validators import IST
from app.models.schema import Conversation, ConversationState, TimelineEvent
from app.tms.client import TmsError
from app.voice.gemini_live import VoiceToolExecutor
from tests.fake_tms import FakeTmsServer
from tests.test_voice import _build_tms_factory, _make_settings, _seed_voice_fixture

pytestmark = pytest.mark.asyncio


async def test_voice_propose_address_distinguishes_tms_outage_from_not_serviceable(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """When TMS pincode lookup fails with 5xx, voice tool must NOT report pincode_not_serviceable."""
    api_key = f"dlv_vpin_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "ADDRESS_INCOMPLETE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )

    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)

    async def _outage(_pincode: str):
        raise TmsError("TMS 503", status_code=503, attempts=3)

    tms_client.check_pincode = _outage  # type: ignore[method-assign]
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=_make_settings(),
        )
        res = await executor.propose_outcome(
            action="address_update",
            pincode="411021",
            line1="Flat 9, Hill Road",
        )
        assert res["ok"] is False
        assert res["error"] != "pincode_not_serviceable"
        assert res["error"] == "tms_pincode_lookup_failed"
    finally:
        await tms_client.aclose()


async def test_voice_confirm_checks_rto_before_writing(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Voice confirm must check current TMS state and refuse to overwrite an RTO_CONFIRMED shipment."""
    api_key = f"dlv_vrto_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )

    fixed_now = datetime(2026, 12, 26, 6, 0, 0, tzinfo=UTC)
    target_date = "2026-12-28"  # Monday IST

    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=_make_settings(),
            clock=lambda: fixed_now,
        )
        prop = await executor.propose_outcome(
            action="reattempt",
            date=target_date,
            slot="morning",
        )
        assert prop["ok"] is True

        # Externally mark the shipment as RTO_CONFIRMED on TMS before customer confirms.
        await tms_client._write_with_meta(
            f"/v1/shipments/{shipment.awb}/rto",
            {"reason": "brand_cancelled"},
            f"ext-rto-{uuid4().hex[:8]}",
        )

        executor.note_agent_speech()
        executor.note_customer_turn("yes")
        res = await executor.confirm_and_write_tms()
        assert res["ok"] is False
        assert res["error"] == "shipment_already_rto_escalated_to_ops"

        # TMS must remain RTO_CONFIRMED with zero reattempt writes.
        state = fake_tms.get_shipment_state(api_key, shipment.awb)
        assert state["status"] == "RTO_CONFIRMED"
        reattempts = [
            r for r in fake_tms.get_request_log() if r["method"] == "POST" and r["path"].endswith("/reattempt")
        ]
        assert reattempts == []

        await db_session.refresh(conv)
        assert conv.state == ConversationState.HUMAN_TAKEOVER.value
        assert conv.pending_action is None
        events = (
            await db_session.execute(
                select(TimelineEvent.event_type, TimelineEvent.payload_masked).where(
                    TimelineEvent.conversation_id == conv.id
                )
            )
        ).all()
        assert any(
            et == "guard_triggered" and (pl or {}).get("kind") == "change_after_return"
            for et, pl in events
        )
    finally:
        await tms_client.aclose()


async def test_voice_confirm_preserves_second_pending_request_under_also(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Confirming the first action on voice must NOT drop a second request queued under 'also'."""
    api_key = f"dlv_valso_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )

    fixed_now = datetime(2026, 12, 26, 6, 0, 0, tzinfo=UTC)
    target_date = "2026-12-28"
    waiting_addr = {
        "action": "address_update",
        "pincode": "411021",
        "city": "Pune",
        "line1": "Flat 12, Rose Street",
        "landmark": "Near Park",
    }
    conv.state = ConversationState.AWAITING_CONFIRMATION.value
    conv.pending_action = {
        "action": "reattempt",
        "date": target_date,
        "slot": "morning",
        "note": "",
        "also": waiting_addr,
    }
    await db_session.commit()

    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=_make_settings(),
            clock=lambda: fixed_now,
        )
        executor.note_agent_speech()
        executor.note_customer_turn("yes")
        executor.read_out = conv.pending_action
        res = await executor.confirm_and_write_tms()
        assert res["ok"] is True
        assert res["action"] == "reattempt"
        assert res.get("pending_next") is not None
        assert res["pending_next"]["action"] == "address_update"
        assert res["pending_next"]["line1"] == "[REDACTED]"

        await db_session.refresh(conv)
        assert conv.final_action == "reattempt"
        assert conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert conv.pending_action is not None
        assert conv.pending_action["action"] == "address_update"
        assert conv.pending_action["line1"] == "Flat 12, Rose Street"

        # The yes was for the first request only: the second needs the customer to answer.
        early = await executor.confirm_and_write_tms()
        assert early == {"ok": False, "error": "ask_customer_and_wait_for_reply"}
        executor.note_agent_speech()
        executor.note_customer_turn("yes")
        second = await executor.confirm_and_write_tms()
        assert second["ok"] is True
        assert second["action"] == "address_update"
    finally:
        await tms_client.aclose()


async def test_voice_opt_out_after_booking_preserves_final_action(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """A voice STOP after a completed rescue must preserve final_action so metrics still count it."""
    api_key = f"dlv_vstop_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": shipment.awb,
            "ndr_id": shipment.ndr_id,
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411045",
            "status": "open",
        },
    )
    conv.state = ConversationState.RESOLVED.value
    conv.final_action = "reattempt"
    conv.resolved_at = datetime.now(UTC)
    await db_session.commit()

    factory = _build_tms_factory(fake_tms, db_engine)
    tms_client = factory(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=_make_settings(),
        )
        res = await executor.opt_out_customer()
        assert res["ok"] is True

        await db_session.refresh(conv)
        assert conv.opted_out is True
        assert conv.state == ConversationState.OPTED_OUT.value
        assert conv.final_action == "reattempt"
    finally:
        await tms_client.aclose()


async def test_stop_in_the_chat_survives_a_return_check_on_the_call(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    api_key = f"dlv_vstop_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake_tms.seed_shipment(api_key, {"awb": shipment.awb, "ndr_id": shipment.ndr_id, "brand_name": "boAt"})
    tms_client = _build_tms_factory(fake_tms, db_engine)(api_key)
    try:
        executor = VoiceToolExecutor(
            session=db_session,
            shipment=shipment,
            conversation=conv,
            brand=brand,
            tms_client=tms_client,
            settings=_make_settings(),
        )
        await executor.propose_outcome(action="prepaid")
        executor.note_agent_speech()
        executor.note_customer_turn("yes")

        async def returned_after_a_stop() -> bool:
            await db_session.execute(
                update(Conversation)
                .where(Conversation.id == conv.id)
                .values(state=ConversationState.OPTED_OUT.value, opted_out=True)
                .execution_options(synchronize_session=False)
            )
            await db_session.commit()
            return True

        executor._is_being_returned = returned_after_a_stop
        res = await executor.confirm_and_write_tms()
        assert res["error"] == "conversation_opted_out"
        await db_session.refresh(conv)
        assert conv.state == ConversationState.OPTED_OUT.value
    finally:
        await tms_client.aclose()
