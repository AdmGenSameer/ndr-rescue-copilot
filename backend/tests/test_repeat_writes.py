"""Changing a booking back and forth writes once per real change, never twice for the same one."""

import asyncio
from contextlib import asynccontextmanager
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import hash_tms_key
from app.models.schema import IdempotencyLedger, RateLimitBucket, Shipment, TimelineEvent
from app.tms.client import TmsRetryableError
from app.tms.writeback import (
    TmsWriteUnknownOutcomeError,
    compute_idempotency_key,
    execute_idempotent_write,
)
from tests.fake_tms import FakeTmsServer
from tests.test_orchestrator import _make_tms_client
from tests.test_tms_client import _create_shipment, _make_committed_session_factory

_A = {"date": "2026-12-26", "slot": "morning", "note": ""}
_B = {"date": "2026-12-28", "slot": "evening", "note": ""}


class _Writer:
    def __init__(self, session, client, fake, api_key, shipment) -> None:
        self.session, self.client, self.fake = session, client, fake
        self.api_key, self.shipment = api_key, shipment

    async def write(self, action: str, payload: dict[str, Any], session=None, client=None):
        path = {"address_update": "address"}.get(action, action)
        return await execute_idempotent_write(
            session or self.session,
            client or self.client,
            self.shipment,
            None,
            action,
            f"/v1/shipments/{self.shipment.awb}/{path}",
            payload,
        )

    def tms_events(self) -> list[str]:
        return [e["detail"] for e in self.fake.get_write_events(self.api_key, self.shipment.awb)]

    def state(self) -> dict[str, Any]:
        return self.fake.get_shipment_state(self.api_key, self.shipment.awb)

    def posts(self) -> list[dict[str, Any]]:
        return [r for r in self.fake.get_request_log(self.api_key) if r["method"] == "POST"]


@asynccontextmanager
async def _writer(session: AsyncSession):
    fake = FakeTmsServer(rpm_limit=1000)
    api_key, awb = f"key-{uuid4().hex[:8]}", f"AWB-{uuid4().hex[:8].upper()}"
    ndr_id = f"NDR-{uuid4().hex[:8]}"
    fake.register_tenant(api_key)
    fake.seed_shipment(api_key, {"awb": awb, "ndr_id": ndr_id})
    shipment = await _create_shipment(session, api_key=api_key, awb=awb, ndr_id=ndr_id)
    client, http_client = _make_tms_client(session, fake, api_key)
    try:
        yield _Writer(session, client, fake, api_key, shipment)
    finally:
        await http_client.aclose()


def test_first_revision_keeps_the_existing_key() -> None:
    first = compute_idempotency_key("tenant", "AWB-1", "NDR-1", "reattempt", _A)
    assert compute_idempotency_key("tenant", "AWB-1", "NDR-1", "reattempt", _A, revision=0) == first
    later = compute_idempotency_key("tenant", "AWB-1", "NDR-1", "reattempt", _A, revision=2)
    assert later != first
    huge = compute_idempotency_key("tenant", "A" * 200, "N" * 200, "reattempt", _A, revision=2)
    assert len(huge) <= 255
    assert huge != compute_idempotency_key("tenant", "A" * 200, "N" * 200, "reattempt", _A)


async def test_changing_back_to_the_first_booking_is_a_third_write(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        for payload in (_A, _B, _A):
            assert (await writer.write("reattempt", payload)).deduped is False
        assert len(writer.tms_events()) == 3
        assert writer.state()["next_attempt"] == {"date": _A["date"], "slot": _A["slot"]}


async def test_repeating_the_booking_that_stands_sends_nothing(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        for payload in (_A, _B, _A):
            await writer.write("reattempt", payload)
        assert (await writer.write("reattempt", _A)).deduped is True
        assert len(writer.posts()) == 3


async def test_changing_back_to_an_earlier_address_is_a_new_write(db_session: AsyncSession) -> None:
    # The ledger masks street lines, so both addresses look the same in its stored payload.
    one = {"line1": "1 Rose Street", "landmark": "", "city": "Pune", "pincode": "411021"}
    two = {**one, "line1": "2 Lily Street"}
    async with _writer(db_session) as writer:
        writer.fake.seed_pincode("411021")
        for payload in (one, two, one):
            await writer.write("address_update", payload)
        assert len(writer.tms_events()) == 3
        assert writer.state()["address_line1"] == "1 Rose Street"


async def test_retry_after_a_lost_answer_reuses_the_key(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await writer.write("reattempt", _A)
        await writer.write("reattempt", _B)

        # The write lands, but every answer is lost and the state check fails too.
        real_get = writer.client.get_shipment

        async def _down(_awb: str):
            from app.tms.client import TmsRetryableError

            raise TmsRetryableError("down", status_code=503, attempts=1)

        writer.client.get_shipment = _down
        writer.fake.lose_next_write_response(count=10)
        with pytest.raises(TmsWriteUnknownOutcomeError):
            await writer.write("reattempt", _A)
        writer.fake._lost_write_queue.clear()
        writer.client.get_shipment = real_get

        await writer.write("reattempt", _A)
        assert len(writer.tms_events()) == 3
        assert len({r["idempotency_key"] for r in writer.posts()}) == 3


async def test_booking_again_after_a_return_is_not_mistaken_for_a_repeat(
    db_session: AsyncSession,
) -> None:
    async with _writer(db_session) as writer:
        await writer.write("reattempt", _A)
        await writer.write("rto", {"reason": "no longer needed"})
        await writer.write("reattempt", _A)  # e.g. by the ops desk
        assert writer.state()["status"] == "REATTEMPT_SCHEDULED"
        await writer.write("rto", {"reason": "no longer needed"})
        assert writer.state()["status"] == "RTO_CONFIRMED"


async def test_rebooking_after_a_return_does_not_replay_a_booking_with_a_lost_answer(
    db_session: AsyncSession,
) -> None:
    async with _writer(db_session) as writer:
        real_get = writer.client.get_shipment

        async def unreadable(awb: str):
            raise TmsRetryableError("down", status_code=503)

        writer.client.get_shipment = unreadable
        writer.fake.lose_next_write_response(count=10)
        with pytest.raises(TmsWriteUnknownOutcomeError):
            await writer.write("reattempt", _A)
        writer.fake._lost_write_queue.clear()
        writer.client.get_shipment = real_get

        await writer.write("rto", {"reason": "no longer needed"})
        await writer.write("reattempt", _A)
        assert writer.state()["status"] == "REATTEMPT_SCHEDULED"


async def test_same_return_with_another_reason_is_written_once(db_session: AsyncSession) -> None:
    async with _writer(db_session) as writer:
        await writer.write("rto", {"reason": "no longer needed"})
        assert (await writer.write("rto", {"reason": "customer changed mind"})).deduped is True
        assert len(writer.posts()) == 1


async def test_two_simultaneous_confirmations_book_once() -> None:
    """Real, separately committed sessions, on a shipment that already has two bookings."""
    engine, factory = _make_committed_session_factory()
    async with factory() as first, factory() as second:
        async with _writer(first) as writer:
            await first.commit()
            shipment = writer.shipment
            tenant = hash_tms_key(writer.api_key)
            other_client, other_http = _make_tms_client(second, writer.fake, writer.api_key)
            try:
                await writer.write("reattempt", _A)
                await writer.write("reattempt", _B)
                results = await asyncio.gather(
                    writer.write("reattempt", _A),
                    writer.write("reattempt", _A, session=second, client=other_client),
                )
                assert all(result.ok for result in results)
                assert len(writer.tms_events()) == 3
            finally:
                await other_http.aclose()
                for model in (TimelineEvent, IdempotencyLedger, RateLimitBucket):
                    await first.execute(delete(model).where(model.tms_key_hash == tenant))
                await first.execute(delete(Shipment).where(Shipment.id == shipment.id))
                await first.commit()
                assert (
                    await first.execute(select(Shipment).where(Shipment.id == shipment.id))
                ).first() is None
    await engine.dispose()
