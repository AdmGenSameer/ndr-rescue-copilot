"""Reconciling write-backs whose responses were all lost, against live TMS shapes."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.language import Language
from app.agent.templates import render_template
from app.models.schema import (
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
    Shipment,
)
from app.services.orchestrator import Orchestrator
from app.tms.schemas import TmsShipment
from app.tms.writeback import (
    TmsWriteUnknownOutcomeError,
    _reconcile_shipment_write,
    execute_idempotent_write,
)
from tests.fake_tms import FakeTmsServer
from tests.test_orchestrator import (
    _make_settings,
    _make_tms_client,
    _seed_brand,
    _seed_shipment_and_tms,
)

# _make_tms_client uses max_retries=2, so one write makes three attempts.
_ATTEMPTS = 3
_FRIDAY = datetime(2026, 12, 25, 4, 30, tzinfo=UTC)

_REATTEMPT = {"action": "reattempt", "date": "2026-12-26", "slot": "morning"}
_ADDRESS = {
    "action": "address_update",
    "line1": "Flat 9, Invented Heights",
    "landmark": "Opposite Blue Gate",
    "city": "Pune",
    "pincode": "411021",
}
_CASES = [
    pytest.param(_REATTEMPT, "REATTEMPT_SCHEDULED", "RESOLVED", id="reattempt"),
    pytest.param(_ADDRESS, "ADDRESS_UPDATED", "RESOLVED", id="address"),
    pytest.param({"action": "prepaid"}, "PAYMENT_LINK_SENT", "RESOLVED", id="prepaid"),
    pytest.param(
        {"action": "rto", "reason": "customer_requested"},
        "RTO_CONFIRMED",
        "RTO_CONFIRMED",
        id="rto",
    ),
    pytest.param(None, "CUSTOMER_OPTED_OUT", "OPTED_OUT", id="opt_out"),
]


async def _setup(session: AsyncSession) -> tuple[FakeTmsServer, str, str, Shipment]:
    fake = FakeTmsServer()
    api_key = f"key-{uuid4().hex[:10]}"
    awb = f"AWB-{uuid4().hex[:8].upper()}"
    await _seed_brand(session, f"Brand-{awb}")
    shipment = await _seed_shipment_and_tms(
        session, fake, api_key=api_key, awb=awb, brand_name=f"Brand-{awb}"
    )
    return fake, api_key, awb, shipment


async def _confirm(
    session: AsyncSession,
    fake: FakeTmsServer,
    api_key: str,
    shipment: Shipment,
    pending: dict[str, Any] | None,
) -> tuple[Any, list[str]]:
    """Put ``pending`` in front of the customer and say Yes (or send STOP when None)."""
    orch = Orchestrator(settings=_make_settings(), clock=lambda: _FRIDAY)
    tms_client, http_client = _make_tms_client(session, fake, api_key)
    try:
        conv, _ = await orch.start_conversation(session, shipment, channel="whatsapp_web")
        if pending is not None:
            conv.pending_action = dict(pending)
            conv.state = ConversationState.AWAITING_CONFIRMATION.value
            await session.commit()
        replies = await orch.handle_customer_message(
            session, conv.id, "STOP" if pending is None else "Yes", tms_client
        )
        await session.refresh(conv)
        return conv, replies
    finally:
        await http_client.aclose()


async def _ledger_status(session: AsyncSession, awb: str) -> str:
    return (
        await session.execute(
            select(IdempotencyLedger.status).where(IdempotencyLedger.awb == awb)
        )
    ).scalar_one()


@pytest.mark.parametrize(("pending", "event", "state"), _CASES)
async def test_write_that_landed_is_confirmed_when_every_response_is_lost(
    db_session: AsyncSession, pending: dict[str, Any] | None, event: str, state: str
) -> None:
    fake, api_key, awb, shipment = await _setup(db_session)
    fake.lose_next_write_response(_ATTEMPTS, mode="timeout")

    conv, replies = await _confirm(db_session, fake, api_key, shipment, pending)

    assert [e["event"] for e in fake.get_write_events(api_key, awb)] == [event]
    assert await _ledger_status(db_session, awb) == IdempotencyStatus.SUCCEEDED.value
    assert conv.state == ConversationState[state].value
    assert len(replies) == 1
    assert replies[0] != render_template("write_pending_reconcile", Language.EN, awb=awb)


@pytest.mark.parametrize(("pending", "event", "state"), _CASES)
async def test_write_that_never_landed_is_not_reported_as_success(
    db_session: AsyncSession, pending: dict[str, Any] | None, event: str, state: str
) -> None:
    fake, api_key, awb, shipment = await _setup(db_session)
    # Every POST fails before the TMS does anything; reads work.
    fake.fail_next_5xx(_ATTEMPTS, status_code=503, writes_only=True)

    conv, replies = await _confirm(db_session, fake, api_key, shipment, pending)

    assert fake.get_write_events(api_key, awb) == []
    assert await _ledger_status(db_session, awb) == IdempotencyStatus.UNKNOWN_TIMEOUT.value
    if pending is None:
        # STOP is honoured locally even when the TMS could not be told.
        assert conv.state == ConversationState.OPTED_OUT.value
    else:
        assert conv.state == ConversationState.HUMAN_TAKEOVER.value
        assert replies == [render_template("write_pending_reconcile", Language.EN, awb=awb)]


async def test_old_booking_in_timeline_does_not_confirm_a_failed_rebooking(
    db_session: AsyncSession,
) -> None:
    """A -> B -> A: the timeline still lists A, but B is what the courier will do."""
    fake, api_key, awb, shipment = await _setup(db_session)
    endpoint = f"/v1/shipments/{awb}/reattempt"
    booking_a = {"date": "2026-12-26", "slot": "morning", "note": ""}
    booking_b = {"date": "2026-12-28", "slot": "evening", "note": ""}
    tms_client, http_client = _make_tms_client(db_session, fake, api_key)
    try:
        await tms_client.write(endpoint, booking_a, "other-key-a")
        await tms_client.write(endpoint, booking_b, "other-key-b")
        fake.fail_next_5xx(_ATTEMPTS, status_code=503)
        with pytest.raises(TmsWriteUnknownOutcomeError):
            await execute_idempotent_write(
                db_session, tms_client, shipment, None, "reattempt", endpoint, booking_a
            )
    finally:
        await http_client.aclose()
    assert fake.get_shipment_state(api_key, awb)["next_attempt"]["slot"] == "evening"


def _remote(**overrides: Any) -> TmsShipment:
    body: dict[str, Any] = {
        "awb": "DLVT0009",
        "status": "NDR",
        "payment_mode": "COD",
        "address": {"line1": "1, Old Lane", "city": "Pune", "pincode": "411021"},
        "next_attempt": None,
        "opted_out": False,
        "timeline": [],
    }
    body.update(overrides)
    return TmsShipment.model_validate(body)


_ADDRESS_PAYLOAD = {k: v for k, v in _ADDRESS.items() if k != "action"}
_ADDRESS_REMOTE = dict(_ADDRESS_PAYLOAD)


@pytest.mark.parametrize(
    ("action", "payload", "remote"),
    [
        pytest.param(
            "reattempt",
            {"date": "2026-12-26", "slot": "morning", "note": ""},
            {
                "status": "RTO_CONFIRMED",
                "next_attempt": {"date": "2026-12-26", "slot": "morning"},
            },
            id="booking-overridden-by-rto",
        ),
        pytest.param(
            "address_update",
            _ADDRESS_PAYLOAD,
            {"address": {**_ADDRESS_REMOTE, "line1": "Flat 8, Invented Heights"}},
            id="other-flat-same-pincode",
        ),
        pytest.param(
            "address_update",
            _ADDRESS_PAYLOAD,
            {"address": {k: v for k, v in _ADDRESS_REMOTE.items() if k != "landmark"}},
            id="landmark-missing-remotely",
        ),
        pytest.param(
            "address_update",
            _ADDRESS_PAYLOAD,
            {"address": {"city": "Pune", "pincode": "411021"}},
            id="line1-missing-remotely",
        ),
        pytest.param(
            "rto",
            {"reason": "customer_requested"},
            {
                "status": "REATTEMPT_SCHEDULED",
                "timeline": [
                    {
                        "at": "2026-12-25T10:00:00.000Z",
                        "event": "RTO_CONFIRMED",
                        "detail": "customer_requested",
                    }
                ],
            },
            id="rto-overwritten-by-reattempt",
        ),
    ],
)
def test_reconcile_rejects_state_that_differs_from_the_request(
    action: str, payload: dict[str, Any], remote: dict[str, Any]
) -> None:
    landed, _ = _reconcile_shipment_write(_remote(**remote), action, payload)
    assert landed is False


def test_reconcile_accepts_address_without_optional_landmark() -> None:
    payload = {**_ADDRESS_PAYLOAD, "landmark": ""}
    address = {k: v for k, v in _ADDRESS_REMOTE.items() if k != "landmark"}
    landed, _ = _reconcile_shipment_write(_remote(address=address), "address_update", payload)
    assert landed is True
