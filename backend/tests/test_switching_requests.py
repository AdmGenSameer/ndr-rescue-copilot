"""Asking for a new time and a new address in either order keeps both."""

from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.ops_routes import _mask_pending_action as ops_mask
from app.models.schema import ConversationState
from app.services.orchestrator import _mask_pending_action
from app.voice.gemini_live import _mask_pending_payload as voice_mask
from tests.test_perk_questions import _TOMORROW_MORNING, _chat, _turn

_SATURDAY = "2026-12-26"
_ADDRESS = "New address: Flat 12, Rose Street, near City Mall, 411021"
_NO_PINCODE = "New address: Flat 12, Rose Street, near City Mall"


def _propose(**reattempt: Any):
    return _turn("propose_reattempt", reattempt=reattempt)


def _tms(chat) -> dict[str, Any]:
    return chat.fake.get_shipment_state(chat.api_key, chat.awb)


def _assert_both_written(chat) -> None:
    assert _tms(chat)["next_attempt"] == {"date": _SATURDAY, "slot": "morning"}
    assert "Rose Street" in _tms(chat)["address_line1"]
    assert _tms(chat)["pincode"] == "411021"
    assert len(chat.writes()) == 2
    assert chat.conv.state == ConversationState.RESOLVED.value
    assert chat.conv.pending_action is None


async def test_time_then_address(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say(_ADDRESS)
        reply = await chat.say("Yes")
        # The address is saved; the time is a separate question with its own yes.
        assert len(chat.writes()) == 1
        assert _SATURDAY in reply and "Yes" in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_day_then_address_asks_for_the_slot_afterwards(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("tomorrow", _propose(day_offset=1))
        await chat.say(_NO_PINCODE)
        await chat.say("411021")
        assert _SATURDAY in await chat.say("Yes")
        await chat.say("morning")
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_full_address_then_time(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_ADDRESS)
        await chat.say("and tomorrow morning", _propose(**_TOMORROW_MORNING))
        reply = await chat.say("Yes")
        assert "Rose Street" in reply and len(chat.writes()) == 1
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_address_without_pincode_then_time(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_NO_PINCODE)
        await chat.say("and tomorrow morning", _propose(**_TOMORROW_MORNING))
        reply = await chat.say("Yes")
        assert "pincode" in reply and len(chat.writes()) == 1
        await chat.say("411021")
        assert chat.conv.pending_action["action"] == "address_update"
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_pincode_sent_before_the_time_is_confirmed(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_NO_PINCODE)
        await chat.say("and tomorrow morning", _propose(**_TOMORROW_MORNING))
        assert "Rose Street" in await chat.say("411021")
        await chat.say("Yes")
        await chat.say("Yes")
        _assert_both_written(chat)


async def test_slot_changed_while_the_address_is_open(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say(_ADDRESS)
        assert _SATURDAY in await chat.say("evening")
        assert chat.conv.pending_action["slot"] == "evening"


async def test_no_drops_both(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say(_ADDRESS)
        await chat.say("No")
        assert chat.conv.pending_action is None


async def test_choosing_a_return_drops_what_was_held(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _propose(**_TOMORROW_MORNING))
        await chat.say("no, return it", _turn("propose_rto"))
        await chat.say("Yes")
        assert chat.conv.state == ConversationState.RTO_CONFIRMED.value
        assert chat.conv.pending_action is None


@pytest.mark.parametrize("mask", [_mask_pending_action, ops_mask, voice_mask])
async def test_a_held_address_is_masked_everywhere(db_session: AsyncSession, mask: Any) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(_ADDRESS)
        await chat.say("and tomorrow morning", _propose(**_TOMORROW_MORNING))
        assert "Rose Street" in str(chat.conv.pending_action)
        masked = str(mask(chat.conv.pending_action))
        assert "Rose Street" not in masked and "City Mall" not in masked
