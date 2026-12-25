"""After a booking, return or address change the chat keeps answering, and changes stay two-turn."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import is_acknowledgement
from app.agent.templates import TEMPLATES, render_template
from app.models.schema import ConversationState, Language
from tests.test_perk_questions import _TOMORROW_MORNING, _chat, _model_must_not_run, _turn

_SATURDAY, _MONDAY = "2026-12-26", "2026-12-28"
_DESK = "ops-help@dellivery.example"
_ADDRESS = "New address: Flat 12, Rose Street, near City Mall, 411021"


def _propose(**reattempt: Any):
    return _turn("propose_reattempt", reattempt=reattempt)


async def _booked(chat) -> None:
    await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
    await chat.say("Yes")
    assert chat.conv.state == ConversationState.RESOLVED.value


async def _returned(chat) -> None:
    await chat.say("I don't want it any more", _turn("propose_rto"))
    await chat.say("Yes")
    assert chat.conv.state == ConversationState.RTO_CONFIRMED.value


def _attempt(chat) -> dict[str, Any]:
    return chat.fake.get_shipment_state(chat.api_key, chat.awb)["next_attempt"]


def _status(chat, key: str = "standing_reattempt", **fields: Any) -> str:
    return render_template(key, Language.EN, awb=chat.awb, **fields)


@pytest.mark.parametrize(
    "text",
    ["thanks", "Thank you!", "ok thanks", "👍", "🙏", "haan ji", "theek hai, shukriya", "धन्यवाद जी", "நன்றி"],
)
def test_acknowledgements_are_recognised(text: str) -> None:
    assert is_acknowledgement(text)


@pytest.mark.parametrize("text", ["", "?", "ok?", "thanks but evening", "no", "ok cancel it"])
def test_anything_more_is_not_just_an_acknowledgement(text: str) -> None:
    assert not is_acknowledgement(text)


@pytest.mark.parametrize("text", ["Thanks!", "ok thanks", "haan ji", "👍"])
async def test_thanks_after_a_booking_is_answered_without_the_model(
    db_session: AsyncSession, text: str
) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        resolved_at = chat.conv.resolved_at
        reply = await chat.say(text)
        assert reply == render_template("followup_ack", Language(chat.conv.language))
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.final_action == "reattempt"
        assert chat.conv.resolved_at == resolved_at
        assert len(chat.writes()) == 1


@pytest.mark.parametrize(
    ("text", "model", "date", "slot"),
    [
        ("evening please", None, _SATURDAY, "evening"),
        ("actually evening is better", _propose(slot="evening"), _SATURDAY, "evening"),
        ("make it Monday", _propose(day_offset=3), _MONDAY, "morning"),
        ("Monday evening", _propose(day_offset=3, slot="evening"), _MONDAY, "evening"),
    ],
)
async def test_new_time_after_a_booking_is_confirmed_then_written_once(
    db_session: AsyncSession, text: str, model: Any, date: str, slot: str
) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        reply = await chat.say(text, model)
        assert date in reply and slot in reply
        assert len(chat.writes()) == 1  # nothing new before the yes
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.next_reminder_at is None and chat.conv.next_voice_at is None

        await chat.say("Yes")
        assert len(chat.writes()) == 2
        assert _attempt(chat) == {"date": date, "slot": slot}
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.final_action == "reattempt"


async def test_changing_back_and_forth_ends_on_the_last_choice(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        for slot in ("evening", "morning"):
            await chat.say(slot)
            await chat.say("Yes")
            assert _attempt(chat)["slot"] == slot
        assert len(chat.writes()) == 3


async def test_no_to_a_change_keeps_the_booking(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        await chat.say("evening")
        reply = await chat.say("No")
        assert _status(chat, date=_SATURDAY, slot="morning") in reply
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.pending_action is None
        assert chat.conv.final_action == "reattempt"
        await chat.say("Yes")
        assert len(chat.writes()) == 1


@pytest.mark.parametrize("pending", [False, True])
async def test_asking_for_the_time_already_booked_writes_nothing(
    db_session: AsyncSession, pending: bool
) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        if pending:
            await chat.say("evening")
        reply = await chat.say("keep tomorrow morning", _propose(**_TOMORROW_MORNING))
        assert reply == _status(chat, date=_SATURDAY, slot="morning")
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.pending_action is None


@pytest.mark.parametrize("intent", ["clarify", "off_topic_redirect", "confirm_pending", "reject_pending"])
async def test_other_messages_after_a_booking_get_the_booking_not_model_text(
    db_session: AsyncSession, intent: str
) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        reply = await chat.say("when will it come?", _turn(intent, "It is booked for Tuesday"))
        assert reply == _status(chat, date=_SATURDAY, slot="morning")
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_side_question_keeps_an_open_change_open(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        await chat.say("evening")
        reply = await chat.say("who is the driver?", _turn("clarify", "No idea"))
        assert "evening" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        await chat.say("Yes")
        assert _attempt(chat)["slot"] == "evening"


async def test_perk_question_after_a_booking_is_refused_and_stays_resolved(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        assert "cannot promise" in await chat.say("any discount?")
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_insult_after_a_booking_keeps_the_rescue(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        await chat.say("You useless idiots!")
        assert chat.conv.state == ConversationState.RESOLVED.value
        assert chat.conv.final_action == "reattempt"
        await chat.say("evening")
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value


async def test_model_failure_after_a_booking_stays_resolved(db_session: AsyncSession) -> None:
    from tests.test_model_failure import _FlakyModel, _server_error

    async with _chat(db_session) as chat:
        await _booked(chat)
        await chat.say("hmm what about it", _FlakyModel(9, _server_error(401)))
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_return_after_a_booking_needs_its_own_yes(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        await chat.say("cancel it, I don't want it", _turn("propose_rto"))
        assert len(chat.writes()) == 1
        await chat.say("Yes")
        assert chat.fake.get_shipment_state(chat.api_key, chat.awb)["status"] == "RTO_CONFIRMED"
        assert chat.conv.state == ConversationState.RTO_CONFIRMED.value
        assert chat.conv.final_action == "rto"


async def test_slot_after_an_address_update_is_a_normal_booking(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_ADDRESS)
        await chat.say("Yes")
        assert _status(chat, "standing_address_update") == await chat.say(
            "is it saved?", _turn("clarify", "Yes")
        )
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say("Yes")
        assert _attempt(chat) == {"date": _SATURDAY, "slot": "morning"}
        assert chat.conv.final_action == "reattempt"
        assert len(chat.writes()) == 2


async def test_address_after_a_booking_keeps_the_booking(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await _booked(chat)
        await chat.say(_ADDRESS)
        await chat.say("Yes")
        assert len(chat.writes()) == 2
        assert _attempt(chat) == {"date": _SATURDAY, "slot": "morning"}
        # The next "evening" still means the booked day.
        await chat.say("evening")
        assert chat.conv.pending_action["date"] == _SATURDAY


@pytest.mark.parametrize(
    ("text", "model"),
    [
        ("Actually please deliver it tomorrow", _propose(day_offset=1)),
        ("don't return it", _turn("reject_pending")),
        ("I'll pay online instead", _turn("propose_prepaid")),
        (_ADDRESS, None),
        ("evening please", _propose(slot="evening")),
    ],
)
async def test_change_of_mind_after_a_return_goes_to_the_desk(
    db_session: AsyncSession, text: str, model: Any
) -> None:
    async with _chat(db_session) as chat:
        await _returned(chat)
        reply = await chat.say(text, model)
        assert reply == _status(chat, "return_change_handoff", escalation_contact=_DESK)
        assert chat.conv.state == ConversationState.HUMAN_TAKEOVER.value
        assert chat.conv.final_action == "rto"
        assert len(chat.writes()) == 1


async def test_other_messages_after_a_return(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _returned(chat)
        assert await chat.say("thanks") == render_template("followup_ack", Language.EN)
        for intent in ("clarify", "propose_rto"):
            assert await chat.say("when is pickup?", _turn(intent)) == _status(chat, "standing_rto")
        assert chat.conv.state == ConversationState.RTO_CONFIRMED.value
        assert len(chat.writes()) == 1


async def test_a_released_booking_is_still_known(db_session: AsyncSession) -> None:
    """The desk's release puts a chat back in AWAITING_REPLY, whatever was booked before."""
    async with _chat(db_session) as chat:
        await _booked(chat)
        chat.conv.state = ConversationState.AWAITING_REPLY.value
        await db_session.commit()
        assert await chat.say("ok") == render_template("followup_ack", Language.EN)
        assert chat.conv.state == ConversationState.RESOLVED.value


@pytest.mark.parametrize("prepare", [_booked, _returned])
async def test_stop_works_after_the_order_is_settled(db_session: AsyncSession, prepare: Any) -> None:
    async with _chat(db_session) as chat:
        await prepare(chat)
        await chat.say("STOP")
        assert chat.conv.state == ConversationState.OPTED_OUT.value
        assert chat.fake.get_shipment_state(chat.api_key, chat.awb)["opted_out"] is True


@pytest.mark.parametrize("text", ["STOP", "message mat karo"])
async def test_stop_is_honoured_while_a_person_has_the_chat(
    db_session: AsyncSession, text: str
) -> None:
    async with _chat(db_session) as chat:
        chat.conv.state = ConversationState.HUMAN_TAKEOVER.value
        await db_session.commit()
        await chat.say(text)
        assert chat.conv.opted_out is True
        assert chat.fake.get_shipment_state(chat.api_key, chat.awb)["opted_out"] is True


async def test_other_messages_stay_with_the_person_who_has_the_chat(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        chat.conv.state = ConversationState.HUMAN_TAKEOVER.value
        await db_session.commit()
        for text in ("Yes", "hello?"):
            assert (
                await chat.orch.handle_customer_message(
                    db_session, chat.conv.id, text, chat.client, model_override=_model_must_not_run()
                )
                == []
            )


def test_status_texts_ask_nothing() -> None:
    """A question here would turn the next "yes" into an answer nobody is waiting for."""
    for key in TEMPLATES:
        if key.startswith(("standing_", "followup_")):
            for language in Language:
                assert "?" not in render_template(key, language, awb="A1", date=_MONDAY, slot="morning")
