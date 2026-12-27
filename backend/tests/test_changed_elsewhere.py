"""The brand can change a shipment in the TMS itself, so our ledger alone can't prove a booking."""

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.templates import render_template
from app.models.schema import ConversationState, Language
from app.tms.client import TmsRetryableError
from app.tms.writeback import TmsWriteUnknownOutcomeError
from tests.test_followups import _DESK, _attempt, _booked, _propose
from tests.test_ops_retry_guards import _AUTH, _posts, _setup, _slot, _write
from tests.test_api_eval import _make_async_client
from tests.test_perk_questions import _TOMORROW_MORNING, _chat
from tests.test_repeat_writes import _A, _B, _writer

pytestmark = pytest.mark.asyncio

_MOVED = {"date": "2026-12-29", "slot": "evening"}


def _move(fake, api_key: str, awb: str, **fields) -> None:
    fake._tenants[api_key].shipments[awb].update({"status": "REATTEMPT_SCHEDULED", **fields})


async def _lost(writer, payload) -> None:
    """The booking lands on the TMS, but no answer and no status check gets through."""
    real_get = writer.client.get_shipment

    async def down(_awb: str):
        raise TmsRetryableError("down", status_code=503, attempts=1)

    writer.client.get_shipment = down
    writer.fake.lose_next_write_response(count=10)
    with pytest.raises(TmsWriteUnknownOutcomeError):
        await writer.write("reattempt", payload)
    writer.fake._lost_write_queue.clear()
    writer.client.get_shipment = real_get


async def test_a_repeat_books_again_when_the_booking_was_moved_elsewhere(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await writer.write("reattempt", _A)
        _move(writer.fake, writer.api_key, writer.shipment.awb, next_attempt=dict(_MOVED))
        assert (await writer.write("reattempt", _A)).deduped is False
        assert writer.state()["next_attempt"] == {"date": _A["date"], "slot": _A["slot"]}
        assert len(writer.posts()) == 2
        assert (await writer.write("reattempt", _A)).deduped is True
        assert len(writer.posts()) == 2


@pytest.mark.parametrize("status", ["OUT_FOR_DELIVERY", "DELIVERED", "RTO_CONFIRMED"])
async def test_a_repeat_sends_nothing_once_the_parcel_has_moved_on(
    db_session: AsyncSession, status: str
) -> None:
    async with _writer(db_session) as writer:
        await writer.write("reattempt", _A)
        _move(writer.fake, writer.api_key, writer.shipment.awb, status=status, next_attempt=None)
        await writer.write("reattempt", _A)
        assert len(writer.posts()) == 1


async def test_a_repeat_sends_nothing_when_the_tms_cannot_be_read(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await writer.write("reattempt", _A)

        async def down(_awb: str):
            raise TmsRetryableError("down", status_code=503, attempts=1)

        writer.client.get_shipment = down
        assert (await writer.write("reattempt", _A)).deduped is True
        assert len(writer.posts()) == 1


async def test_a_replayed_answer_is_not_taken_for_a_booking(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await _lost(writer, _A)
        _move(writer.fake, writer.api_key, writer.shipment.awb, next_attempt=dict(_MOVED))
        await writer.write("reattempt", _A)
        assert writer.state()["next_attempt"] == {"date": _A["date"], "slot": _A["slot"]}
        assert len(writer.tms_events()) == 2


async def test_a_replayed_answer_stays_unknown_when_the_tms_cannot_be_read(
    db_session: AsyncSession,
) -> None:
    async with _writer(db_session) as writer:
        await _lost(writer, _A)

        async def down(_awb: str):
            raise TmsRetryableError("down", status_code=503, attempts=1)

        real_get, writer.client.get_shipment = writer.client.get_shipment, down
        with pytest.raises(TmsWriteUnknownOutcomeError):
            await writer.write("reattempt", _A)
        writer.client.get_shipment = real_get
        assert (await writer.write("reattempt", _A)).ok
        assert len(writer.tms_events()) == 1


async def test_the_second_pass_does_not_depend_on_another_read(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await _lost(writer, _A)
        _move(writer.fake, writer.api_key, writer.shipment.awb, next_attempt=dict(_MOVED))
        real_get, reads = writer.client.get_shipment, []

        async def one_read(awb: str):
            reads.append(awb)
            if len(reads) > 1:
                raise TmsRetryableError("down", status_code=503, attempts=1)
            return await real_get(awb)

        writer.client.get_shipment = one_read
        await writer.write("reattempt", _A)
        assert writer.state()["next_attempt"]["slot"] == _A["slot"]


async def test_desk_can_rebook_after_a_refused_retry(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    payload = _slot("morning")
    app, fake, api_key, shipment, conv, key = await _setup(db_session, db_engine, "reattempt", payload)
    async with httpx.AsyncClient(transport=fake.transport(), base_url="http://tms") as tms:
        await tms.post(
            f"/v1/shipments/{shipment.awb}/reattempt",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Idempotency-Key": key},
        )
    _move(fake, api_key, shipment.awb, next_attempt={"date": payload["date"], "slot": "evening"})
    async with _make_async_client(app) as client:
        retry = await client.post(f"/api/conversations/{conv.id}/retry-write", json={}, headers=_AUTH)
        assert retry.status_code == 409 and "new booking" in retry.text
        booked = await _write(client, conv, action="reattempt", date=payload["date"], slot="morning")
    assert booked.status_code == 200, booked.text
    assert fake.get_shipment_state(api_key, shipment.awb)["next_attempt"]["slot"] == "morning"
    assert _posts(fake) == 4  # landed, refused retry, replay, then the real booking


async def test_chat_asks_instead_of_saying_already_booked(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        wanted = dict(_attempt(chat))
        _move(chat.fake, chat.api_key, chat.awb, next_attempt={**wanted, "slot": "evening"})
        reply = await chat.say("tomorrow morning please", _propose(**_TOMORROW_MORNING))
        assert "Yes" in reply and wanted["date"] in reply
        assert chat.conv.state == ConversationState.AWAITING_CONFIRMATION.value
        assert len(chat.writes()) == 1
        await chat.say("Yes")
        assert _attempt(chat) == wanted
        assert chat.conv.state == ConversationState.RESOLVED.value


async def test_chat_does_not_say_booked_when_the_brand_started_a_return(db_session: AsyncSession) -> None:
    async with _chat(db_session) as chat:
        await _booked(chat)
        _move(chat.fake, chat.api_key, chat.awb, status="RTO_CONFIRMED")
        tokens = chat.conv.input_tokens
        reply = await chat.say("tomorrow morning please", _propose(**_TOMORROW_MORNING))
        assert reply == render_template(
            "return_change_handoff", Language.EN, awb=chat.awb, escalation_contact=_DESK
        )
        assert chat.conv.state == ConversationState.HUMAN_TAKEOVER.value
        assert chat.conv.input_tokens > tokens  # the model turn is still paid for
        assert len(chat.writes()) == 1


async def test_a_different_slot_is_still_one_write_each(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        for payload in (_A, _B):
            await writer.write("reattempt", payload)
        assert len(writer.posts()) == 2
