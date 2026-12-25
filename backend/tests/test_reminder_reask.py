"""The one reminder repeats an open question, and a yes to it still counts."""

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.schema import ConversationState, Message
from tests.test_perk_questions import _FRIDAY, _TOMORROW_MORNING, _chat, _turn

_ADDRESS = "New address: Flat 12, Rose Street, near City Mall, 411021"


async def _remind(chat) -> str:
    (text,) = await chat.orch.send_reminder(chat.session, chat.conv.id)
    await chat.session.refresh(chat.conv)
    # The worker's voice step looks for this state.
    assert chat.conv.state == ConversationState.REMINDER_SENT.value
    return text


async def _propose(chat) -> None:
    await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))


async def test_reminder_repeats_the_question_and_yes_books(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _propose(chat)
        text = await _remind(chat)
        assert chat.awb in text and "2026-12-26" in text and "morning" in text
        await chat.say("Yes")
        assert len(chat.writes()) == 1
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_yes_still_books_after_the_voice_step(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _propose(chat)
        await _remind(chat)
        await chat.orch.escalate_to_voice(chat.session, chat.conv.id)
        await chat.say("Yes")
        assert len(chat.writes()) == 1


async def test_side_question_after_the_reminder_keeps_it_confirmable(
    db_session: AsyncSession,
) -> None:
    async with _chat(db_session) as chat:
        await _propose(chat)
        await _remind(chat)
        await chat.say("who are you?", _turn("off_topic_redirect"))
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        await chat.say("Yes")
        assert len(chat.writes()) == 1


async def test_reminder_asks_for_the_missing_slot(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow", _turn("propose_reattempt", reattempt={"day_offset": 1}))
        assert "2026-12-26" in await _remind(chat)
        await chat.say("evening")
        assert chat.conv.pending_action["date"] == "2026-12-26"


async def test_reminder_drops_a_date_that_has_passed(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _propose(chat)
        chat.orch._clock = lambda: _FRIDAY + timedelta(days=3)
        assert "2026-12-26" not in await _remind(chat)
        await chat.say("Yes", _turn("confirm_pending"))
        assert chat.writes() == []


async def test_reminder_never_stores_the_address_unmasked(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_ADDRESS)
        text = await _remind(chat)
        assert "Rose Street" in text  # the customer has to see what they confirm
        masked = (
            await db_session.execute(
                select(Message.body_masked).where(Message.conversation_id == chat.conv.id)
            )
        ).scalars().all()
        assert not [body for body in masked if "Rose Street" in body or "City Mall" in body]


@pytest.mark.parametrize("remind_first", [False, True])
async def test_nothing_is_confirmable_after_the_desk_releases_a_chat(
    db_session: AsyncSession, remind_first: bool
) -> None:
    """The desk may have agreed something else, so an old question can't be answered any more."""
    async with _chat(db_session) as chat:
        await _propose(chat)
        await _release(chat)
        assert chat.conv.pending_action is None
        if remind_first:
            assert "2026-12-26" not in await _remind(chat)
        await chat.say("Yes", _turn("confirm_pending"))
        assert chat.writes() == []


async def _release(chat) -> None:
    from types import SimpleNamespace

    from app.api.ops_routes import TakeoverRequest, release_conversation, takeover_conversation

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    await takeover_conversation(str(chat.conv.id), request, TakeoverRequest(), chat.session)
    await release_conversation(str(chat.conv.id), request, chat.session)
    await chat.session.refresh(chat.conv)
