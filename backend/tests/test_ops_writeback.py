"""Tests for plan tasks 5.1 (ops write-back) and 5.2 (retry/reconcile unknown write)."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.agent.validators import IST
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.main import create_app
from app.models.schema import (
    Conversation,
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.models.seed import seed_default_brands
from app.services.orchestrator import Orchestrator
from app.tms.writeback import compute_idempotency_key
from tests.fake_tms import FakeTmsServer
from tests.test_api_eval import _build_tms_factory, _make_async_client, _make_settings, _override_db
from tests.test_orchestrator import _function_model_returning

pytestmark = pytest.mark.asyncio


def _next_non_sunday_ist(days_ahead: int = 1) -> str:
    candidate = datetime.now(UTC).astimezone(IST).date() + timedelta(days=days_ahead)
    if candidate.weekday() == 6:
        candidate += timedelta(days=1)
    return candidate.isoformat()


async def _seed_takeover_conv(
    db_session: AsyncSession,
    fake_tms: FakeTmsServer,
    *,
    api_key: str,
    enc_key: str,
    state: str = ConversationState.HUMAN_TAKEOVER.value,
    pending_action: dict | None = None,
) -> tuple[Shipment, Conversation]:
    await seed_default_brands(db_session)
    fake_tms.register_tenant(api_key)
    awb = f"AWB-OPS-{uuid4().hex[:6].upper()}"
    fake_tms.seed_shipment(
        api_key,
        {
            "awb": awb,
            "ndr_id": f"NDR-{awb}",
            "brand_name": "boAt",
            "reason_code": "CUSTOMER_NOT_REACHABLE",
            "city": "Pune",
            "pincode": "411021",
            "status": "open",
        },
    )
    shipment = Shipment(
        tms_key_hash=hash_tms_key(api_key),
        tms_key_ref=encrypt_secret(api_key, enc_key),
        awb=awb,
        ndr_id=f"NDR-{awb}",
        brand_name="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        customer_phone_hash=hash_phone("9876543210"),
        city="Pune",
        pincode="411021",
        source="poll",
    )
    db_session.add(shipment)
    await db_session.flush()
    conv = Conversation(
        shipment_id=shipment.id,
        tms_key_hash=shipment.tms_key_hash,
        awb=awb,
        state=state,
        channel="whatsapp_web",
        language="en",
        taken_over_by="ops" if state == ConversationState.HUMAN_TAKEOVER.value else None,
        pending_action=pending_action,
        is_eval=False,
        opted_out=False,
    )
    db_session.add(conv)
    await db_session.commit()
    return shipment, conv


async def test_ops_writeback_requires_auth_and_takeover_and_writes_with_ops_actor(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Task 5.1: ops writeback validates, checks takeover, writes TMS, sets final_action/resolved_at, logs actor=ops."""
    api_key = f"dlv_opswb_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    settings = _make_settings(OPS_API_TOKEN="ops-wb")
    shipment, conv = await _seed_takeover_conv(
        db_session,
        fake_tms,
        api_key=api_key,
        enc_key=settings.DATA_ENCRYPTION_KEY,
        state=ConversationState.AWAITING_REPLY.value,
    )

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)
    headers = {"Authorization": "Bearer ops-wb"}
    target_date = _next_non_sunday_ist(1)

    async with _make_async_client(app) as client:
        # Unauthenticated rejected.
        unauth = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "reattempt", "date": target_date, "slot": "morning"},
        )
        assert unauth.status_code == 401

        # Requires HUMAN_TAKEOVER first.
        not_taken = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "reattempt", "date": target_date, "slot": "morning"},
            headers=headers,
        )
        assert not_taken.status_code == 409

        # Take over then reject Sunday date.
        await client.post(f"/api/conversations/{conv.id}/takeover", headers=headers)
        sunday_resp = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "reattempt", "date": "2026-12-27", "slot": "morning"},
            headers=headers,
        )
        assert sunday_resp.status_code == 422

        # Reject invalid address pincode (format and unserviceable).
        bad_pin = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "address_update", "line1": "Flat 10", "pincode": "9999"},
            headers=headers,
        )
        assert bad_pin.status_code == 422

        # Valid reattempt write-back succeeds and sets metrics fields.
        ok = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={"action": "reattempt", "date": target_date, "slot": "afternoon", "note": "Ring bell"},
            headers=headers,
        )
        assert ok.status_code == 200
        body = ok.json()
        assert body["ok"] is True
        assert body["final_action"] == "reattempt"
        assert body["state"] == ConversationState.RESOLVED.value

        state = fake_tms.get_shipment_state(api_key, shipment.awb)
        assert state["next_attempt"] == {"date": target_date, "slot": "afternoon"}

        await db_session.refresh(conv)
        assert conv.final_action == "reattempt"
        assert conv.resolved_at is not None
        assert conv.state == ConversationState.RESOLVED.value
        assert conv.taken_over_by is None

        events = (
            await db_session.execute(
                select(TimelineEvent).where(
                    TimelineEvent.conversation_id == conv.id,
                    TimelineEvent.event_type == "outcome_confirmed",
                )
            )
        ).scalars().all()
        assert len(events) == 1
        assert events[0].actor == TimelineActor.OPS.value
        assert events[0].payload_masked["pending"]["note"] == "[REDACTED]"


async def test_ops_retry_write_reconciles_from_tms_without_second_post(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Task 5.2: if the unknown write actually landed on TMS, retry-write reconciles via GET with zero POSTs."""
    api_key = f"dlv_opsrec_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    settings = _make_settings(OPS_API_TOKEN="ops-rec")
    target_date = _next_non_sunday_ist(1)
    payload = {"date": target_date, "slot": "evening", "note": ""}

    shipment, conv = await _seed_takeover_conv(
        db_session,
        fake_tms,
        api_key=api_key,
        enc_key=settings.DATA_ENCRYPTION_KEY,
    )
    idem_key = compute_idempotency_key(
        shipment.tms_key_hash, shipment.awb, shipment.ndr_id, "reattempt", payload
    )
    conv.pending_action = {
        "action": "ops_reconcile",
        "original_action": "reattempt",
        "idempotency_key": idem_key,
        "status": "unknown_timeout",
    }
    db_session.add(
        IdempotencyLedger(
            idempotency_key=idem_key,
            tms_key_hash=shipment.tms_key_hash,
            awb=shipment.awb,
            action="reattempt",
            request_payload=payload,
            status=IdempotencyStatus.UNKNOWN_TIMEOUT.value,
            attempts=2,
        )
    )
    await db_session.commit()

    # Simulate the lost write having actually succeeded on TMS.
    fake_tms._tenants[api_key].shipments[shipment.awb]["status"] = "REATTEMPT_SCHEDULED"
    fake_tms._tenants[api_key].shipments[shipment.awb]["next_attempt"] = {
        "date": target_date,
        "slot": "evening",
    }
    posts_before = sum(1 for r in fake_tms.get_request_log() if r["method"] == "POST")

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        resp = await client.post(
            f"/api/conversations/{conv.id}/retry-write",
            headers={"Authorization": "Bearer ops-rec"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["reconciled"] is True
        assert body["retried"] is False
        assert body["idempotency_key"] == idem_key

    posts_after = sum(1 for r in fake_tms.get_request_log() if r["method"] == "POST")
    assert posts_after == posts_before
    await db_session.refresh(conv)
    assert conv.state == ConversationState.RESOLVED.value
    assert conv.final_action == "reattempt"
    assert conv.pending_action is None


async def test_ops_retry_write_retries_with_same_idempotency_key(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Task 5.2: if the unknown write did NOT land on TMS, retry-write POSTs with the exact same key."""
    api_key = f"dlv_opsret_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    settings = _make_settings(OPS_API_TOKEN="ops-ret")
    target_date = _next_non_sunday_ist(1)
    payload = {"date": target_date, "slot": "morning", "note": ""}

    shipment, conv = await _seed_takeover_conv(
        db_session,
        fake_tms,
        api_key=api_key,
        enc_key=settings.DATA_ENCRYPTION_KEY,
    )
    idem_key = compute_idempotency_key(
        shipment.tms_key_hash, shipment.awb, shipment.ndr_id, "reattempt", payload
    )
    conv.pending_action = {
        "action": "ops_reconcile",
        "original_action": "reattempt",
        "idempotency_key": idem_key,
        "status": "unknown_timeout",
    }
    db_session.add(
        IdempotencyLedger(
            idempotency_key=idem_key,
            tms_key_hash=shipment.tms_key_hash,
            awb=shipment.awb,
            action="reattempt",
            request_payload=payload,
            status=IdempotencyStatus.UNKNOWN_TIMEOUT.value,
            attempts=2,
        )
    )
    await db_session.commit()

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)
    async with _make_async_client(app) as client:
        resp = await client.post(
            f"/api/conversations/{conv.id}/retry-write",
            headers={"Authorization": "Bearer ops-ret"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["reconciled"] is False
        assert body["retried"] is True
        assert body["idempotency_key"] == idem_key

    post_keys = [
        r["idempotency_key"]
        for r in fake_tms.get_request_log()
        if r["method"] == "POST" and r["path"].endswith("/reattempt")
    ]
    assert post_keys == [idem_key]
    assert fake_tms.get_shipment_state(api_key, shipment.awb)["next_attempt"] == {
        "date": target_date,
        "slot": "morning",
    }
    await db_session.refresh(conv)
    assert conv.state == ConversationState.RESOLVED.value
    assert conv.final_action == "reattempt"
    assert conv.resolved_at is not None


async def test_ops_writeback_address_update_masks_pii_and_rejects_unserviceable_pincode(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Task 5.1: ops address_update checks serviceability via TMS and masks street/landmark in timeline."""
    api_key = f"dlv_opsaddr_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    fake_tms.seed_pincode("999999", serviceable=False)
    fake_tms.seed_pincode("411021", serviceable=True)
    settings = _make_settings(OPS_API_TOKEN="ops-addr")
    shipment, conv = await _seed_takeover_conv(
        db_session,
        fake_tms,
        api_key=api_key,
        enc_key=settings.DATA_ENCRYPTION_KEY,
    )

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)
    headers = {"Authorization": "Bearer ops-addr"}

    async with _make_async_client(app) as client:
        unserv = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={
                "action": "address_update",
                "line1": "Flat 42, MG Road",
                "pincode": "999999",
            },
            headers=headers,
        )
        assert unserv.status_code == 422

        ok = await client.post(
            f"/api/conversations/{conv.id}/writeback",
            json={
                "action": "address_update",
                "line1": "Flat 42, MG Road",
                "landmark": "Opposite Central Mall",
                "pincode": "411021",
            },
            headers=headers,
        )
        assert ok.status_code == 200
        assert ok.json()["final_action"] == "address_update"

    state = fake_tms.get_shipment_state(api_key, shipment.awb)
    assert state["pincode"] == "411021"
    events = (
        await db_session.execute(
            select(TimelineEvent).where(
                TimelineEvent.conversation_id == conv.id,
                TimelineEvent.event_type == "outcome_confirmed",
            )
        )
    ).scalars().all()
    assert len(events) == 1
    assert events[0].actor == TimelineActor.OPS.value
    assert events[0].payload_masked["pending"]["line1"] == "[REDACTED]"
    assert events[0].payload_masked["pending"]["landmark"] == "[REDACTED]"


async def test_ops_retry_address_update_requires_line1_and_never_sends_redacted(
    db_session: AsyncSession,
    db_engine: AsyncEngine,
) -> None:
    """Task 5.2: retrying a masked address_update requires real line1 rather than sending '[REDACTED]'."""
    api_key = f"dlv_opsraddr_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    settings = _make_settings(OPS_API_TOKEN="ops-raddr")
    payload = {"line1": "House 19, Park Lane", "landmark": "Near Temple", "city": "Pune", "pincode": "411021"}

    shipment, conv = await _seed_takeover_conv(
        db_session,
        fake_tms,
        api_key=api_key,
        enc_key=settings.DATA_ENCRYPTION_KEY,
    )
    idem_key = compute_idempotency_key(
        shipment.tms_key_hash, shipment.awb, shipment.ndr_id, "address_update", payload
    )
    conv.pending_action = {
        "action": "ops_reconcile",
        "original_action": "address_update",
        "idempotency_key": idem_key,
        "status": "unknown_timeout",
    }
    db_session.add(
        IdempotencyLedger(
            idempotency_key=idem_key,
            tms_key_hash=shipment.tms_key_hash,
            awb=shipment.awb,
            action="address_update",
            request_payload={"line1": "[REDACTED]", "landmark": "[REDACTED]", "city": "Pune", "pincode": "411021"},
            status=IdempotencyStatus.UNKNOWN_TIMEOUT.value,
            attempts=1,
        )
    )
    await db_session.commit()

    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine),
        settings_override=settings,
    )
    _override_db(app, db_session)
    headers = {"Authorization": "Bearer ops-raddr"}

    async with _make_async_client(app) as client:
        # Conversation detail exposes unknown_writes cleanly with masked payload.
        detail = await client.get(f"/api/conversations/{conv.id}", headers=headers)
        assert detail.status_code == 200
        assert len(detail.json()["unknown_writes"]) == 1
        assert detail.json()["unknown_writes"][0]["idempotency_key"] == idem_key

        missing = await client.post(
            f"/api/conversations/{conv.id}/retry-write",
            json={},
            headers=headers,
        )
        assert missing.status_code == 422

        retried = await client.post(
            f"/api/conversations/{conv.id}/retry-write",
            json={"line1": "House 19, Park Lane", "landmark": "Near Temple"},
            headers=headers,
        )
        assert retried.status_code == 200
        assert retried.json()["idempotency_key"] == idem_key

    assert fake_tms.get_shipment_state(api_key, shipment.awb)["address_line1"] == "House 19, Park Lane"


async def test_a_new_pincode_needs_its_city(db_session: AsyncSession, db_engine: AsyncEngine) -> None:
    """The TMS keeps the old city when none is sent, so the desk has to name it."""
    api_key = f"dlv_opscity_{uuid4().hex[:8]}"
    fake_tms = FakeTmsServer(rpm_limit=60)
    settings = _make_settings(OPS_API_TOKEN="ops-city")
    shipment, conv = await _seed_takeover_conv(
        db_session, fake_tms, api_key=api_key, enc_key=settings.DATA_ENCRYPTION_KEY
    )
    app = create_app(
        tms_client_factory=_build_tms_factory(fake_tms, db_engine), settings_override=settings
    )
    _override_db(app, db_session)
    body = {"action": "address_update", "line1": "Flat 42, MG Road", "pincode": "600001"}
    async with _make_async_client(app) as client:
        for city, expected in ((None, 422), ("Chennai", 200)):
            resp = await client.post(
                f"/api/conversations/{conv.id}/writeback",
                json={**body, **({"city": city} if city else {})},
                headers={"Authorization": "Bearer ops-city"},
            )
            assert resp.status_code == expected, resp.text
    assert fake_tms.get_shipment_state(api_key, shipment.awb)["city"] == "Chennai"
    assert len([r for r in fake_tms.get_request_log() if r["method"] == "POST"]) == 1


async def test_what_the_desk_types_never_reaches_the_model(
    db_session: AsyncSession, db_engine: AsyncEngine
) -> None:
    api_key = f"dlv_opsmask_{uuid4().hex[:8]}"
    settings = _make_settings(OPS_API_TOKEN="ops-mask")
    shipment, conv = await _seed_takeover_conv(
        db_session, FakeTmsServer(), api_key=api_key, enc_key=settings.DATA_ENCRYPTION_KEY
    )
    shipment.customer_pii_enc = encrypt_secret('{"name": "Aarav Mehta"}', settings.DATA_ENCRYPTION_KEY)
    shipment.address_line1_enc = encrypt_secret("Lotus Residency", settings.DATA_ENCRYPTION_KEY)
    await db_session.commit()
    app = create_app(
        tms_client_factory=_build_tms_factory(FakeTmsServer(), db_engine), settings_override=settings
    )
    _override_db(app, db_session)
    text = "Hi Aarav, not Lotus Residency, we will deliver to Flat 12, Rose Apartments, MG Road"
    async with _make_async_client(app) as client:
        resp = await client.post(
            f"/api/conversations/{conv.id}/reply",
            json={"text": text},
            headers={"Authorization": "Bearer ops-mask"},
        )
    assert resp.status_code == 200, resp.text
    assert resp.json()["message"]["body_raw"] == text

    conv.state = ConversationState.AWAITING_REPLY.value
    await db_session.commit()
    prompts: list[str] = []
    await Orchestrator(settings=_make_settings(TEXT_LLM_MODEL="")).handle_customer_message(
        db_session,
        conv.id,
        "what happens next then",
        None,
        model_override=_function_model_returning(
            {"intent": "clarify", "detected_language": "en", "reply_text": "ok"}, captured_prompts=prompts
        ),
    )
    assert prompts and "agent: Hi [" in prompts[0]
    for secret in ("Aarav", "Lotus", "Rose Apartments", "MG Road"):
        assert secret not in prompts[0]
