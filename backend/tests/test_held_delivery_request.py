"""A date or slot the customer already gave is kept until the re-attempt is complete."""

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guards import slot_only_reply
from app.models.schema import ConversationState
from tests.test_perk_questions import _chat, _turn

_SATURDAY, _MONDAY = "2026-12-26", "2026-12-28"


def _propose(**reattempt):
    return _turn("propose_reattempt", reattempt=reattempt)


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("evening", "evening"),
        ("Morning please", "morning"),
        ("yes, evening slot", "evening"),
        ("shaam ko", "evening"),
        ("haan subah theek hai", "morning"),
        ("दोपहर में", "afternoon"),
        ("शाम को।", "evening"),
        ("மாலை", "evening"),
        ("காலையில்", "morning"),
    ],
)
def test_slot_only_reply_is_recognised(text: str, slot: str) -> None:
    assert slot_only_reply(text) == slot


@pytest.mark.parametrize(
    "text",
    [
        "Good morning",
        "evening?",
        "not evening",
        "morning or evening",
        "tomorrow evening",
        "Monday morning",
        "kal shaam ko",
        "yes",
        "",
    ],
)
def test_anything_beyond_a_slot_goes_to_the_model(text: str) -> None:
    assert slot_only_reply(text) is None


@pytest.mark.parametrize("answer", ["evening please", "shaam ko", "मालूम नहीं"])
async def test_date_is_kept_while_the_slot_is_asked(db_session: AsyncSession, answer: str) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("Monday works", _propose(day_offset=3))
        assert _MONDAY in reply
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value

        # The last answer names no slot the rule knows, so the model supplies it without a date.
        model = None if slot_only_reply(answer) else _propose(slot="evening")
        reply = await chat.say(answer, model)
        assert _MONDAY in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.pending_action["date"] == _MONDAY
        assert chat.conv.pending_action["slot"] == "evening"
        assert chat.writes() == []

        await chat.say("Yes")
        assert len(chat.writes()) == 1


async def test_plain_yes_with_only_a_date_asks_for_the_slot_again(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        reply = await chat.say("Yes")
        assert _MONDAY in reply and "slot" in reply
        assert chat.writes() == []


async def test_plain_no_drops_the_held_date(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        await chat.say("No")
        assert chat.conv.pending_action is None


async def test_new_day_replaces_the_held_one(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        await chat.say("Actually tomorrow morning", _propose(day_offset=1, slot="morning"))
        assert chat.conv.pending_action["date"] == _SATURDAY


async def test_slot_given_first_is_kept_while_the_day_is_asked(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("Evenings are best", _propose(slot="evening"))
        assert "Which day" in reply
        await chat.say("tomorrow", _propose(day_offset=1))
        assert chat.conv.pending_action["slot"] == "evening"
        assert chat.conv.pending_action["date"] == _SATURDAY


@pytest.mark.parametrize(
    ("text", "change", "date", "slot"),
    [
        ("yes but in the evening", {"slot": "evening"}, _SATURDAY, "evening"),
        ("evening", None, _SATURDAY, "evening"),
        ("make it Monday", {"day_offset": 3}, _MONDAY, "morning"),
    ],
)
async def test_changing_one_part_keeps_the_other(
    db_session: AsyncSession, text: str, change: dict | None, date: str, slot: str
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _propose(day_offset=1, slot="morning"))
        reply = await chat.say(text, _propose(**change) if change else None)
        assert date in reply and slot in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert (chat.conv.pending_action["date"], chat.conv.pending_action["slot"]) == (date, slot)
        assert chat.writes() == []


async def test_side_question_does_not_lose_the_held_date(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        await chat.say("Who is the prime minister", _turn("off_topic_redirect"))
        await chat.say("evening")
        assert chat.conv.pending_action["date"] == _MONDAY


async def test_model_is_told_about_the_held_date(db_session: AsyncSession, monkeypatch) -> None:
    from app.agent import llm_agent

    prompts: list[str] = []
    original = llm_agent.format_masked_turn_prompt
    monkeypatch.setattr(
        llm_agent,
        "format_masked_turn_prompt",
        lambda ctx: prompts.append(original(ctx)) or prompts[-1],
    )
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        await chat.say("whenever after lunch", _propose(slot="afternoon"))
    assert f"- held_delivery_request: date {_MONDAY}, slot not chosen yet" in prompts[-1]
    assert "- pending_action_summary: (none)" in prompts[-1]


async def test_model_confirm_with_only_a_date_completes_the_request(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Monday works", _propose(day_offset=3))
        await chat.say("sure, after five", _turn("confirm_pending", reattempt={"slot": "evening"}))
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.pending_action["slot"] == "evening"
        assert chat.writes() == []


@pytest.mark.parametrize(
    ("change", "expected"),
    [({"slot": "evening"}, (_SATURDAY, "evening")), ({"day_offset": 3}, (_MONDAY, "morning"))],
)
async def test_model_confirm_that_changes_the_request_is_asked_again(
    db_session: AsyncSession, change: dict, expected: tuple[str, str]
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _propose(day_offset=1, slot="morning"))
        await chat.say("okay but change it a bit", _turn("confirm_pending", reattempt=change))
        assert chat.writes() == []
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert (chat.conv.pending_action["date"], chat.conv.pending_action["slot"]) == expected


@pytest.mark.parametrize(
    "echo", [{}, {"day_offset": 1, "slot": "morning"}, {"date": _SATURDAY, "slot": "morning"}]
)
async def test_model_confirm_that_repeats_the_request_books_it(
    db_session: AsyncSession, echo: dict
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _propose(day_offset=1, slot="morning"))
        await chat.say("that suits me perfectly", _turn("confirm_pending", reattempt=echo))
        assert len(chat.writes()) == 1
