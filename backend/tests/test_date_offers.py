"""A date we suggest ourselves can be accepted with a plain yes."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.templates import render_template
from app.models.schema import ConversationState, Language
from tests.test_perk_questions import _chat, _turn

_SUNDAY, _MONDAY = "2026-12-27", "2026-12-28"


def _propose(**reattempt):
    return _turn("propose_reattempt", reattempt=reattempt)


@pytest.mark.parametrize("asked", [{"date": _SUNDAY}, {"date": "2027-01-05"}, {"day_offset": 9}])
async def test_yes_to_a_suggested_date_books_it(db_session: AsyncSession, asked: dict) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("that day in the evening", _propose(slot="evening", **asked))
        assert _MONDAY in reply and "evening" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.writes() == []

        await chat.say("Yes")
        assert len(chat.writes()) == 1
        remote = chat.fake.get_shipment_state(chat.api_key, chat.awb)
        assert remote["next_attempt"] == {"date": _MONDAY, "slot": "evening"}


@pytest.mark.parametrize("asked", [{"date": _SUNDAY}, {"day_offset": 9}])
async def test_suggested_date_without_a_slot_asks_for_the_slot(
    db_session: AsyncSession, asked: dict
) -> None:
    async with _chat(db_session) as chat:
        reply = await chat.say("that day", _propose(**asked))
        assert _MONDAY in reply
        assert reply.rstrip().endswith("(morning, afternoon, or evening) for 2026-12-28.")
        assert "Shall I book" not in reply
        assert chat.conv.state == ConversationState.AWAITING_REPLY.value

        await chat.say("Yes")
        assert chat.writes() == []
        await chat.say("morning")
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert chat.conv.pending_action["date"] == _MONDAY


async def test_no_to_a_suggested_date_books_nothing(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("Sunday morning", _propose(date=_SUNDAY, slot="morning"))
        await chat.say("No")
        assert chat.conv.pending_action is None
        assert chat.writes() == []


async def test_held_date_that_has_passed_is_offered_again_as_a_new_date(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow", _propose(day_offset=1))
        chat.orch._clock = lambda: datetime(2026, 12, 28, 4, 30, tzinfo=UTC)
        reply = await chat.say("evening")
        assert _MONDAY in reply
        assert chat.conv.pending_action["date"] == _MONDAY


@pytest.mark.parametrize("language", list(Language))
@pytest.mark.parametrize("key", ["sunday_rollover", "date_out_of_range"])
def test_offer_shows_the_date_and_slot_that_yes_would_book(key: str, language: Language) -> None:
    text = render_template(
        key, language, today="2026-12-25", max_date=_MONDAY, requested_date=_SUNDAY,
        suggested_date=_MONDAY, slot="evening",
    )
    slot = render_template("confirm_reattempt", language, date=_MONDAY, slot="evening")
    assert _MONDAY in text
    label = {"en": "evening", "hinglish": "shaam", "hi": "शाम", "ta": "மாலை"}[language.value]
    assert label in text and label in slot
