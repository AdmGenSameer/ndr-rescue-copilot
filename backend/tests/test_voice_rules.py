"""Voice calls follow the chat rules: a real yes before a write, no false booking, STOP at once."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.guards import GuardKind, check_pre_llm_guards
from app.models.schema import Language
from app.models.schema import Conversation, ConversationState, Message, TimelineEvent
from app.tms.client import TmsPermanentError
from app.voice.gemini_live import (
    CallTurns,
    VoiceToolExecutor,
    build_masked_voice_system_instruction,
    build_voice_tools,
    persist_voice_session_end,
)
from tests.fake_tms import FakeTmsServer
from tests.test_voice import _build_tms_factory, _make_settings, _seed_voice_fixture

pytestmark = pytest.mark.asyncio

_SATURDAY = datetime(2026, 12, 26, 6, 0, 0, tzinfo=UTC)
_MONDAY = "2026-12-28"


@pytest.fixture
async def call(db_session: AsyncSession, db_engine: AsyncEngine) -> Any:
    api_key = f"dlv_vrule_{uuid4().hex[:8]}"
    fake = FakeTmsServer(rpm_limit=60)
    fake.register_tenant(api_key)
    shipment, conv, brand = await _seed_voice_fixture(db_session, api_key=api_key)
    fake.seed_shipment(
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
    client = _build_tms_factory(fake, db_engine)(api_key)
    executor = VoiceToolExecutor(
        session=db_session,
        shipment=shipment,
        conversation=conv,
        brand=brand,
        tms_client=client,
        settings=_make_settings(),
        clock=lambda: _SATURDAY,
    )
    executor.writes = lambda path: [  # type: ignore[attr-defined]
        r for r in fake.get_request_log(api_key) if r["method"] == "POST" and path in r["path"]
    ]
    yield executor
    await client.aclose()


async def _events(call: Any, kind: str) -> list[TimelineEvent]:
    return list(
        (
            await call.session.execute(
                select(TimelineEvent).where(
                    TimelineEvent.conversation_id == call.conversation.id,
                    TimelineEvent.event_type == kind,
                )
            )
        ).scalars()
    )


async def _elsewhere(call: Any, **values: Any) -> None:
    """Change the row behind the call's back, as the chat or the desk would."""
    await call.session.execute(
        update(Conversation)
        .where(Conversation.id == call.conversation.id)
        .values(**values)
        .execution_options(synchronize_session=False)
    )
    await call.session.commit()


async def test_model_cannot_confirm_without_the_customer_answering_the_read_back(call: Any) -> None:
    assert (await call.propose_outcome("reattempt", date=_MONDAY, slot="morning"))["ok"]
    wait = {"ok": False, "error": "ask_customer_and_wait_for_reply"}
    assert await call.confirm_and_write_tms() == wait
    # A late transcript of the request itself is not an answer to the read-back.
    call.note_customer_turn("tomorrow morning")
    assert await call.confirm_and_write_tms() == wait
    call.note_agent_speech()
    assert await call.confirm_and_write_tms() == wait
    call.note_customer_turn("haan ji, theek hai")
    assert (await call.confirm_and_write_tms())["ok"] is True
    assert len(call.writes("/reattempt")) == 1


@pytest.mark.parametrize("reply", ["no", "yes if you give me a discount", ""])
async def test_a_no_or_a_perk_condition_is_not_a_yes(call: Any, reply: str) -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    call.note_agent_speech()
    call.note_customer_turn(reply)
    assert (await call.confirm_and_write_tms())["error"] == "ask_customer_and_wait_for_reply"
    assert call.writes("/reattempt") == []


async def test_takeover_during_the_call_blocks_propose_and_confirm(call: Any) -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    call.note_agent_speech()
    call.note_customer_turn("yes")
    await _elsewhere(call, state=ConversationState.HUMAN_TAKEOVER.value)
    assert (await call.confirm_and_write_tms())["ok"] is False
    again = await call.propose_outcome("reattempt", date=_MONDAY, slot="evening")
    assert again == {"ok": False, "error": "conversation_closed:HUMAN_TAKEOVER"}
    assert call.writes("/reattempt") == []


async def test_stop_typed_in_the_chat_during_the_call_blocks_the_write(call: Any) -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    call.note_agent_speech()
    call.note_customer_turn("yes")
    await _elsewhere(call, opted_out=True, state=ConversationState.OPTED_OUT.value)
    assert (await call.confirm_and_write_tms())["error"] == "conversation_opted_out"
    assert call.writes("/reattempt") == []


async def test_yes_does_not_write_a_request_typed_in_the_chat_meanwhile(call: Any) -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot="evening")
    call.note_agent_speech()
    typed = {"action": "reattempt", "date": "2026-12-29", "slot": "morning", "note": ""}
    await _elsewhere(call, pending_action=typed)
    call.note_customer_turn("yes")
    assert (await call.confirm_and_write_tms())["error"] == "request_changed_in_chat"
    assert call.writes("/reattempt") == []


async def test_a_request_never_read_out_on_this_call_cannot_be_confirmed(call: Any) -> None:
    typed = {"action": "reattempt", "date": _MONDAY, "slot": "morning", "note": ""}
    await _elsewhere(
        call, pending_action=typed, state=ConversationState.AWAITING_CONFIRMATION.value
    )
    call.note_agent_speech()
    call.note_customer_turn("hello")
    assert (await call.confirm_and_write_tms())["error"] == "request_changed_in_chat"
    assert call.writes("/reattempt") == []


async def test_a_failed_write_goes_to_the_desk(call: Any) -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    call.note_agent_speech()
    call.note_customer_turn("yes")

    async def _reject(*_a: Any, **_k: Any) -> Any:
        raise TmsPermanentError("rejected", status_code=422, attempts=1)

    call.tms_client._write_with_meta = _reject
    result = await call.confirm_and_write_tms()
    assert result["ok"] is False
    assert "say" in result
    await call.session.refresh(call.conversation)
    assert call.conversation.state == ConversationState.HUMAN_TAKEOVER.value
    pending = call.conversation.pending_action
    assert (pending["action"], pending["original_action"]) == ("ops_reconcile", "reattempt")
    assert pending["status"] == "failed_permanent"
    assert (await _events(call, "guard_triggered"))[-1].payload_masked["kind"] == (
        "tms_write_permanent_failure"
    )


async def test_opt_out_keeps_an_unknown_write_for_the_desk(call: Any) -> None:
    held = {"action": "ops_reconcile", "original_action": "reattempt", "idempotency_key": "k"}
    call.conversation.pending_action = held
    await call.session.commit()
    assert (await call.opt_out_customer())["ok"] is True
    assert call.conversation.pending_action == held


async def test_new_proposal_keeps_the_address_waiting_from_chat(call: Any) -> None:
    call.conversation.pending_action = {
        "action": "address_update",
        "line1": "Flat 12, Rose Street",
        "landmark": "",
        "city": "Pune",
        "pincode": "411021",
    }
    await call.session.commit()
    result = await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    also = call.conversation.pending_action["also"]
    assert (also["action"], also["line1"]) == ("address_partial", "Flat 12, Rose Street")
    assert "Rose Street" not in str(result)
    assert "Rose Street" not in str((await _events(call, "confirmation_requested"))[0].payload_masked)


async def test_refused_date_returns_the_days_that_are_open(call: Any) -> None:
    result = await call.propose_outcome("reattempt", date="2026-12-27", slot="morning")
    assert result["ok"] is False
    assert result["valid_dates"] == [
        "2026-12-26 (Saturday)",
        "2026-12-28 (Monday)",
        "2026-12-29 (Tuesday)",
    ]


async def test_prompt_lists_open_days_and_forbids_early_booking_claims(call: Any) -> None:
    text = build_masked_voice_system_instruction(
        call.shipment, call.conversation, call.brand, now_utc=_SATURDAY
    )
    assert "2026-12-28 (Monday)" in text
    assert "2026-12-27 (Sunday)" not in text
    assert "not booked" in text.lower()


async def test_tools_block_so_the_agent_waits_for_the_tms() -> None:
    declared = build_voice_tools()[0].function_declarations or []
    assert {str(getattr(d.behavior, "value", d.behavior)) for d in declared} == {"BLOCKING"}


async def test_spoken_stop_opts_out_without_the_model(call: Any) -> None:
    assert await call.finish_customer_turn("Please stop calling me.") is True
    assert call.conversation.opted_out is True
    assert len(call.writes("/opt-out")) == 1


async def test_ordinary_speech_is_not_a_stop(call: Any) -> None:
    assert await call.finish_customer_turn("Don't call before five, bring it in the evening") is False
    assert call.conversation.opted_out is False


@pytest.mark.parametrize(
    "text",
    [
        "இனிமேல் எனக்கு கால் பண்ணாதீங்க.",
        "எனக்கு இனிமே கால் பண்ணாதீங்க",
        "inimel enakku call pannadheenga",
        "Don't call me again",
        "Please do not call me.",
        "mujhe call mat karo",
        "dobara phone mat karna",
        "मुझे फोन मत करो",
    ],
)
async def test_do_not_call_again_is_a_stop(text: str) -> None:
    guard = check_pre_llm_guards(text, Language.EN)
    assert guard is not None and guard.kind == GuardKind.OPT_OUT


@pytest.mark.parametrize(
    "text",
    [
        "காலையில கால் பண்ணாதீங்க, மாலை கொண்டு வாங்க",
        "இப்ப கால் பண்ணாதீங்க",
        "Don't call me now, I am in a meeting",
        "Do not call me in the morning",
        "mujhe call mat karo abhi, meeting hai",
        "subah call mat karna, shaam ko lana",
        "Don't call me again before delivery, just bring it tomorrow",
    ],
)
async def test_do_not_call_at_this_time_is_not_a_stop(text: str) -> None:
    guard = check_pre_llm_guards(text, Language.EN)
    assert guard is None or guard.kind != GuardKind.OPT_OUT


async def test_false_booking_claim_is_flagged_until_a_write_succeeds(call: Any) -> None:
    claim = "Perfect. I have scheduled your delivery for tomorrow evening."
    assert call.is_false_claim(claim) is True
    assert call.is_false_claim("Shall I book tomorrow evening?") is False
    await call.propose_outcome("reattempt", date=_MONDAY, slot="morning")
    call.note_agent_speech()
    call.note_customer_turn("yes")
    await call.confirm_and_write_tms()
    assert call.is_false_claim(claim) is False


async def test_turns_merge_fragments_so_split_addresses_are_masked(call: Any) -> None:
    turns = CallTurns()
    for piece in ("I live at Flat 402, ", "Lotus Residency, ", "Baner Road"):
        turns.add("customer", piece)
    turns.add("agent", "Please do not ")
    turns.add("agent", "say your address.")
    assert len(turns.items) == 2
    await persist_voice_session_end(
        call.session,
        shipment=call.shipment,
        conversation=call.conversation,
        settings=_make_settings(),
        elapsed_seconds=5,
        transcripts=turns.items,
    )
    rows = (
        await call.session.execute(
            select(Message)
            .where(Message.conversation_id == call.conversation.id)
            .order_by(Message.created_at)
        )
    ).scalars().all()
    assert [row.direction for row in rows] == ["inbound", "outbound"]
    assert "Lotus" not in rows[0].body_raw
    assert rows[1].body_raw == "Please do not say your address."


async def test_the_stored_name_is_masked_in_a_saved_call(call: Any) -> None:
    said = datetime.now(UTC)
    await persist_voice_session_end(
        call.session,
        shipment=call.shipment,
        conversation=call.conversation,
        settings=_make_settings(),
        elapsed_seconds=5,
        transcripts=[("customer", "Yes, Aarav speaking", said)],
    )
    saved = (
        await call.session.execute(
            select(Message.body_masked).where(Message.conversation_id == call.conversation.id)
        )
    ).scalar_one()
    assert "speaking" in saved
    assert "Aarav" not in saved


async def _asked(call: Any, slot: str = "morning") -> None:
    await call.propose_outcome("reattempt", date=_MONDAY, slot=slot)
    call.note_agent_speech()


@pytest.mark.parametrize(
    "reply",
    ["How did it?", "hello", "kya?", "haan lekin shaam ko", "shaam theek hai", "subah", "Ich"],
)
async def test_an_unclear_reply_is_not_a_yes(call: Any, reply: str) -> None:
    await _asked(call)
    call.note_customer_turn(reply)
    result = await call.confirm_and_write_tms()
    assert result["error"] == "ask_customer_and_wait_for_reply"
    assert "clear yes" in result["say"]
    assert call.writes("/reattempt") == []


@pytest.mark.parametrize(
    "reply",
    [
        "Yes, book it.",
        "Haan bhai kar do yaar",
        "हां, दे दो।",
        "हाँ सुबह ठीक है",
        "haan subah theek hai",
        "जी हाँ, बुक कर दीजिए",
        "ஆமா, பண்ணுங்க",
        "yes morning is fine",
        "Aamaam, sari.",
        "Seri, pannunga",
        "ఆమమ్, సరే.",
        "ama",
        "यस",
        "ओके ठीक है",
        "Hmm, haan",
        "Achha theek hai",
        "Haan chalo theek hai",
    ],
)
async def test_a_natural_spoken_yes_books(call: Any, reply: str) -> None:
    await _asked(call)
    call.note_customer_turn(reply)
    assert (await call.confirm_and_write_tms())["ok"] is True
    assert len(call.writes("/reattempt")) == 1


async def test_a_yes_heard_in_two_pieces_books(call: Any) -> None:
    await _asked(call)
    call.note_customer_turn("haan")
    call.note_customer_turn(" subah theek hai")
    assert (await call.confirm_and_write_tms())["ok"] is True


async def test_a_condition_heard_after_the_yes_blocks(call: Any) -> None:
    await _asked(call)
    call.note_customer_turn("yes")
    call.note_customer_turn(" but only if it is free")
    assert (await call.confirm_and_write_tms())["ok"] is False
    assert call.writes("/reattempt") == []


async def test_thanks_after_the_yes_keeps_it(call: Any) -> None:
    await _asked(call)
    call.note_customer_turn("yes")
    call.note_agent_speech()
    call.note_customer_turn("thank you")
    assert (await call.confirm_and_write_tms())["ok"] is True


async def test_a_yes_after_being_asked_again_books_once(call: Any) -> None:
    await _asked(call)
    call.note_customer_turn("How did it?")
    assert (await call.confirm_and_write_tms())["ok"] is False
    call.note_agent_speech()
    call.note_customer_turn("haan")
    assert (await call.confirm_and_write_tms())["ok"] is True
    assert len(call.writes("/reattempt")) == 1


async def test_the_agent_speaking_before_the_tool_call_keeps_the_hint(call: Any) -> None:
    await _asked(call)
    call.note_customer_turn("hello")
    call.note_agent_speech()
    assert "clear yes" in (await call.confirm_and_write_tms())["say"]
