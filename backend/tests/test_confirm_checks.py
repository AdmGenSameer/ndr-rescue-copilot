"""What was true when a question was asked is checked again before a yes is written."""

from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.templates import render_template
from app.models.schema import ConversationState, Language, Shipment
from app.tms.client import TmsRetryableError
from app.tms.writeback import execute_idempotent_write
from tests.test_perk_questions import _FRIDAY, _TOMORROW_MORNING, _chat, _turn

_PROPOSALS = [
    pytest.param(
        "tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING), id="reattempt"
    ),
    pytest.param("I will pay online", _turn("propose_prepaid"), id="prepaid"),
    pytest.param("New address: Flat 12, Rose Street, near City Mall, 411021", None, id="address"),
]


def _returned(chat) -> None:
    """The brand returns the parcel in the TMS, outside this app."""
    chat.fake._tenants[chat.api_key].shipments[chat.awb]["status"] = "RTO_CONFIRMED"


async def _tms_down(_awb: str) -> Any:
    raise TmsRetryableError("down", status_code=503, attempts=1)


@pytest.mark.parametrize("days_later", [2, 5])
async def test_yes_after_the_date_has_passed_gets_a_new_offer(
    db_session: AsyncSession, days_later: int
) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
        chat.orch._clock = lambda: _FRIDAY + timedelta(days=days_later)

        reply = await chat.say("Yes")
        assert chat.writes() == []
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        new_date = chat.conv.pending_action["date"]
        assert new_date > "2026-12-26" and new_date in reply
        assert chat.conv.pending_action["slot"] == "morning"

        await chat.say("Yes")
        assert chat.fake.get_shipment_state(chat.api_key, chat.awb)["next_attempt"]["date"] == new_date


@pytest.mark.parametrize(("text", "model"), _PROPOSALS)
async def test_a_parcel_already_being_returned_goes_to_the_desk(
    db_session: AsyncSession, text: str, model: Any
) -> None:
    async with _chat(db_session) as chat:
        chat.fake.seed_pincode("411021")
        await chat.say(text, model)
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        _returned(chat)

        reply = await chat.say("Yes")
        assert reply == render_template(
            "return_change_handoff",
            Language.EN,
            awb=chat.awb,
            escalation_contact="ops-help@dellivery.example",
        )
        assert chat.writes() == []
        assert chat.conv.state == ConversationState.HUMAN_TAKEOVER.value


async def test_a_failed_check_does_not_block_the_booking(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
        chat.client.get_shipment = _tms_down
        await chat.say("Yes")
        assert len(chat.writes()) == 1
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_our_own_return_blocks_even_when_the_check_fails(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("tomorrow morning", _turn("propose_reattempt", reattempt=_TOMORROW_MORNING))
        shipment = (
            await db_session.execute(select(Shipment).where(Shipment.awb == chat.awb))
        ).scalar_one()
        await execute_idempotent_write(
            db_session,
            chat.client,
            shipment,
            None,
            "rto",
            f"/v1/shipments/{chat.awb}/rto",
            {"reason": "customer_requested"},
        )
        chat.client.get_shipment = _tms_down
        await chat.say("Yes")
        assert len(chat.writes()) == 1  # only the return itself
        assert chat.conv.state == ConversationState.HUMAN_TAKEOVER.value


async def test_a_return_needs_no_extra_check(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await chat.say("I don't want it", _turn("propose_rto"))
        await chat.say("Yes")
        assert chat.conv.state == ConversationState.RTO_CONFIRMED.value
