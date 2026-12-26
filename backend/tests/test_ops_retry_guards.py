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


async def _detail(client: httpx.AsyncClient, conv: Conversation) -> dict:
    resp = await client.get(f"/api/conversations/{conv.id}", headers=_AUTH)
    assert resp.status_code == 200, resp.text
    return resp.json()


async def _write(client: httpx.AsyncClient, conv: Conversation, **body) -> httpx.Response:
    return await client.post(f"/api/conversations/{conv.id}/writeback", json=body, headers=_AUTH)


async def test_unknown_write_is_no_longer_listed_after_a_newer_booking(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    old = _slot("morning")
    app, _, _, _, conv, key = await _setup(db_session, db_engine, "reattempt", old)
    async with _make_async_client(app) as client:
        assert [w["idempotency_key"] for w in (await _detail(client, conv))["unknown_writes"]] == [key]
        assert (await _write(client, conv, action="reattempt", date=old["date"], slot="evening")).status_code == 200
        assert (await _detail(client, conv))["unknown_writes"] == []


@pytest.mark.parametrize("action,payload", [("rto", {"reason": "x"}), ("opt_out", {})])
async def test_unrelated_booking_does_not_hide_an_unknown_return_or_stop(
    db_session: AsyncSession, db_engine: AsyncEngine, action: str, payload: dict
) -> None:
    app, _, _, _, conv, key = await _setup(db_session, db_engine, action, payload)
    async with _make_async_client(app) as client:
        assert (await _write(client, conv, action="prepaid")).status_code == 200
        assert [w["idempotency_key"] for w in (await _detail(client, conv))["unknown_writes"]] == [key]


async def test_retry_the_tms_rejects_is_marked_as_failed(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    payload = {"line1": "House 19, Park Lane", "landmark": "", "city": "Pune", "pincode": "999999"}
    app, fake, _, _, conv, _ = await _setup(db_session, db_engine, "address_update", payload)
    fake.seed_pincode("999999", serviceable=False)
    async with _make_async_client(app) as client:
        resp = await client.post(
            f"/api/conversations/{conv.id}/retry-write", json={"line1": payload["line1"]}, headers=_AUTH
        )
        assert resp.status_code == 422, resp.text
        detail = await _detail(client, conv)
    assert detail["pending_action"]["status"] == "failed_permanent"
    assert detail["unknown_writes"] == []


async def test_booking_over_a_return_needs_an_explicit_override(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    app, fake, api_key, shipment, conv, _ = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    fake._tenants[api_key].shipments[shipment.awb]["status"] = "RTO_CONFIRMED"
    body = {"action": "reattempt", "date": _next_non_sunday_ist(1), "slot": "evening"}
    async with _make_async_client(app) as client:
        refused = await _write(client, conv, **body)
        assert refused.status_code == 409, refused.text
        assert refused.json()["detail"]["code"] == "return_in_progress"
        assert _posts(fake) == 0
        allowed = await _write(client, conv, **body, override_return=True)
    assert allowed.status_code == 200, allowed.text
    assert fake.get_shipment_state(api_key, shipment.awb)["status"] == "REATTEMPT_SCHEDULED"


async def test_nothing_is_booked_when_the_return_check_cannot_read_the_tms(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    app, fake, _, _, conv, _ = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    fake.fail_next_5xx(3)
    async with _make_async_client(app) as client:
        resp = await _write(client, conv, action="prepaid")
    assert resp.status_code == 502, resp.text
    assert _posts(fake) == 0


async def test_sunday_refusal_is_readable(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    app, _, _, _, conv, _ = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    async with _make_async_client(app) as client:
        resp = await _write(client, conv, action="reattempt", date="2020-01-05", slot="morning")
    assert resp.status_code == 422
    assert "suggested=" not in resp.text and "_" not in resp.json()["detail"]


@pytest.mark.parametrize(
    "final_action,expected",
    [("reattempt", "RESOLVED"), ("rto", "RTO_CONFIRMED"), (None, "AWAITING_REPLY"), ("close_politely", "AWAITING_REPLY")],
)
async def test_release_returns_a_booked_chat_to_its_settled_state(
    db_session: AsyncSession, db_engine: AsyncEngine, final_action: str | None, expected: str
) -> None:
    app, _, _, _, conv, _ = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    conv.pending_action = None
    conv.final_action = final_action
    await db_session.commit()
    async with _make_async_client(app) as client:
        resp = await client.post(f"/api/conversations/{conv.id}/release", headers=_AUTH)
    assert resp.json()["state"] == expected


@pytest.mark.parametrize("answer_lost", [False, True])
async def test_override_really_rebooks_the_same_values_after_a_return_made_elsewhere(
    db_session: AsyncSession, db_engine: AsyncEngine, answer_lost: bool
) -> None:
    payload = _slot("morning")
    app, fake, api_key, shipment, conv, key = await _setup(db_session, db_engine, "reattempt", payload)
    async with httpx.AsyncClient(transport=fake.transport(), base_url="http://tms") as tms:
        sent = await tms.post(
            f"/v1/shipments/{shipment.awb}/reattempt",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Idempotency-Key": key},
        )
        assert sent.status_code == 200
    if not answer_lost:
        row = await db_session.get(IdempotencyLedger, key)
        row.status = IdempotencyStatus.SUCCEEDED.value
        await db_session.commit()
    fake._tenants[api_key].shipments[shipment.awb]["status"] = "RTO_CONFIRMED"
    async with _make_async_client(app) as client:
        resp = await _write(
            client, conv, action="reattempt", date=payload["date"], slot="morning", override_return=True
        )
    assert resp.status_code == 200, resp.text
    assert fake.get_shipment_state(api_key, shipment.awb)["status"] == "REATTEMPT_SCHEDULED"


@pytest.mark.parametrize("body", [{"action": "prepaid"}, {"action": "address_update", "line1": "Flat 7", "pincode": "411021"}])
async def test_only_a_reattempt_can_override_a_return(
    db_session: AsyncSession, db_engine: AsyncEngine, body: dict
) -> None:
    app, fake, api_key, shipment, conv, _ = await _setup(db_session, db_engine, "reattempt", _slot("morning"))
    fake._tenants[api_key].shipments[shipment.awb]["status"] = "RTO_CONFIRMED"
    async with _make_async_client(app) as client:
        resp = await _write(client, conv, **body, override_return=True)
    assert resp.status_code == 409, resp.text
    assert isinstance(resp.json()["detail"], str)
    assert _posts(fake) == 0
