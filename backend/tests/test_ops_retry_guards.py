"""An ops retry of an unknown write must never overwrite something newer or claim a false success."""

from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.main import create_app
from app.models.schema import (
    Conversation,
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
)
from app.tms.writeback import compute_idempotency_key
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import _build_tms_factory, _make_async_client, _make_settings, _override_db
from tests.test_ops_writeback import _next_non_sunday_ist, _seed_takeover_conv

pytestmark = pytest.mark.asyncio

_AUTH = {"Authorization": "Bearer ops-guard"}


async def _setup(db_session, db_engine, action, payload, *, state=ConversationState.HUMAN_TAKEOVER.value):
    """A chat with one unknown write of ``action`` that the TMS has not seen."""
    api_key = f"dlv_guard_{uuid4().hex[:8]}"
    fake = FakeTmsServer(rpm_limit=200)
    settings = _make_settings(OPS_API_TOKEN="ops-guard")
    shipment, conv = await _seed_takeover_conv(
        db_session, fake, api_key=api_key, enc_key=settings.DATA_ENCRYPTION_KEY, state=state
    )
    key = compute_idempotency_key(shipment.tms_key_hash, shipment.awb, shipment.ndr_id, action, payload)
    conv.pending_action = {"action": "ops_reconcile", "original_action": action, "idempotency_key": key}
    stored = {k: ("[REDACTED]" if k in {"line1", "landmark"} and v else v) for k, v in payload.items()}
    db_session.add(
        IdempotencyLedger(
            idempotency_key=key,
            tms_key_hash=shipment.tms_key_hash,
            awb=shipment.awb,
            action=action,
            request_payload=stored,
            status=IdempotencyStatus.UNKNOWN_TIMEOUT.value,
            attempts=2,
        )
    )
    await db_session.commit()
    app = create_app(tms_client_factory=_build_tms_factory(fake, db_engine), settings_override=settings)
    _override_db(app, db_session)
    return app, fake, api_key, shipment, conv, key


def _posts(fake) -> int:
    return sum(1 for r in fake.get_request_log() if r["method"] == "POST")


async def _ledger_status(db_session, key) -> str:
    return (
        await db_session.execute(
            select(IdempotencyLedger.status).where(IdempotencyLedger.idempotency_key == key)
        )
    ).scalar_one()


def _slot(slot: str) -> dict:
    return {"date": _next_non_sunday_ist(1), "slot": slot, "note": ""}


async def test_retry_is_refused_after_a_newer_booking(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    old = _slot("morning")
    app, fake, api_key, shipment, conv, key = await _setup(db_session, db_engine, "reattempt", old)
    async with _make_async_client(app) as client:
        newer = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "reattempt", "date": old["date"], "slot": "evening"},
            headers=_AUTH,
        )
        assert newer.status_code == 200
        await db_session.refresh(conv)
        conv.state = ConversationState.HUMAN_TAKEOVER.value
        await db_session.commit()
        before = _posts(fake)
        resp = await client.post(
            f"/api/conversations/{conv.id}/retry-write", json={"idempotency_key": key}, headers=_AUTH
        )
    assert resp.status_code == 409, resp.text
    assert _posts(fake) == before
    assert fake.get_shipment_state(api_key, shipment.awb)["next_attempt"]["slot"] == "evening"


async def test_retry_is_refused_once_the_parcel_is_being_returned(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    app, fake, api_key, shipment, conv, key = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    fake._tenants[api_key].shipments[shipment.awb]["status"] = "RTO_CONFIRMED"
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/retry-write", headers=_AUTH)
    assert resp.status_code == 409, resp.text
    assert _posts(fake) == 0
    assert await _ledger_status(db_session, key) == IdempotencyStatus.UNKNOWN_TIMEOUT.value


async def test_retry_sends_nothing_when_the_tms_cannot_be_read(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    app, fake, _, _, conv, key = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    fake.fail_next_5xx(3)  # the GET and its two retries
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/retry-write", headers=_AUTH)
    assert resp.status_code == 502, resp.text
    assert _posts(fake) == 0
    assert await _ledger_status(db_session, key) == IdempotencyStatus.UNKNOWN_TIMEOUT.value


async def test_retry_refuses_a_date_that_has_passed(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    payload = {"date": "2026-01-05", "slot": "morning", "note": ""}
    app, fake, _, _, conv, _ = await _setup(db_session, db_engine, "reattempt", payload)
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/retry-write", headers=_AUTH)
    assert resp.status_code == 409, resp.text
    assert _posts(fake) == 0


async def test_retyped_address_is_not_reported_as_saved_when_the_tms_kept_the_old_one(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    payload = {"line1": "House 19, Park Lane", "landmark": "", "city": "Pune", "pincode": "411021"}
    app, fake, api_key, shipment, conv, key = await _setup(db_session, db_engine, "address_update", payload)
    # The first attempt landed, then someone changed the address again outside this app.
    async with httpx.AsyncClient(transport=fake.transport(), base_url="http://tms") as tms:
        sent = await tms.post(
            f"/v1/shipments/{shipment.awb}/address",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Idempotency-Key": key},
        )
        assert sent.status_code == 200
    async with _make_async_client(app) as client:
        resp = await client.post(
            f"/api/conversations/{conv.id}/retry-write", json={"line1": "House 91, Park Lane"}, headers=_AUTH
        )
    assert resp.status_code == 409, resp.text
    assert await _ledger_status(db_session, key) == IdempotencyStatus.UNKNOWN_TIMEOUT.value
    await db_session.refresh(conv)
    assert conv.state == ConversationState.HUMAN_TAKEOVER.value


async def test_retry_needs_takeover(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    app, fake, _, _, conv, _ = await _setup(
        db_session, db_engine, "reattempt", _slot("morning"), state=ConversationState.AWAITING_REPLY.value
    )
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/retry-write", headers=_AUTH)
    assert resp.status_code == 409, resp.text
    assert _posts(fake) == 0


async def test_an_unknown_stop_can_always_be_retried(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    app, fake, api_key, shipment, conv, _ = await _setup(
        db_session, db_engine, "opt_out", {}, state=ConversationState.AWAITING_REPLY.value
    )
    fake.fail_next_5xx(3)  # even an unreadable TMS must not hold back a STOP
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/retry-write", headers=_AUTH)
    assert resp.status_code == 200, resp.text
    assert fake.get_shipment_state(api_key, shipment.awb)["opted_out"] is True
    await db_session.refresh(conv)
    assert conv.state == ConversationState.AWAITING_REPLY.value


async def test_voice_escalate_says_so_when_nothing_happened(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    app, _, _, _, conv, _ = await _setup(
        db_session, db_engine, "reattempt", _slot("morning"), state=ConversationState.AWAITING_REPLY.value
    )
    conv.final_action = "reattempt"
    await db_session.commit()
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/voice-escalate", headers=_AUTH)
    assert resp.status_code == 409, resp.text
