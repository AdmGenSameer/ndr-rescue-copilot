"""Database model, constraint, tenant isolation, and seed tests."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import hash_phone, hash_tms_key
from app.models.schema import (
    ActionType,
    BrandConfig,
    Conversation,
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
    Language,
    Message,
    OptOut,
    RateLimitBucket,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.models.seed import DEFAULT_BRANDS, seed_default_brands

EXPECTED_BRAND_NAMES = {
    "The Souled Store",
    "Bombay Shaving Co",
    "boAt",
    "Lenskart Lite",
    "Sugar Cosmetics",
    "Snitch",
    "Wakefit",
    "Bewakoof",
    "Plum",
    "Mamaearth",
    "__default__",
}


async def test_same_awb_different_tms_key_hash_isolated(db_session: AsyncSession) -> None:
    """Two tenants may share an AWB, while duplicate (tms_key_hash, awb) fails."""
    tenant_a = hash_tms_key("tms-key-tenant-alpha")
    tenant_b = hash_tms_key("tms-key-tenant-beta")
    phone_hash = hash_phone("+91 9876543210")

    s_a = Shipment(
        tms_key_hash=tenant_a,
        awb="AWB-SHARED-001",
        ndr_id="NDR-001",
        brand_name="boAt",
        reason_code="CUSTOMER_NOT_REACHABLE",
        attempt_no=1,
        payment_mode="COD",
        cod_amount=Decimal("999.00"),
        customer_phone_hash=phone_hash,
        city="Bengaluru",
        pincode="560001",
        preferred_language=Language.EN.value,
        tms_status="open",
        source="eval",
    )
    s_b = Shipment(
        tms_key_hash=tenant_b,
        awb="AWB-SHARED-001",
        ndr_id="NDR-001",
        brand_name="boAt",
        reason_code="ADDRESS_ISSUE",
        attempt_no=2,
        payment_mode="COD",
        cod_amount=Decimal("1299.00"),
        customer_phone_hash=phone_hash,
        city="Pune",
        pincode="411021",
        preferred_language=None,
        tms_status="open",
        source="eval",
    )
    db_session.add_all([s_a, s_b])
    await db_session.commit()

    rows = (
        await db_session.scalars(
            select(Shipment).where(Shipment.awb == "AWB-SHARED-001")
        )
    ).all()
    assert len(rows) == 2
    assert {r.tms_key_hash for r in rows} == {tenant_a, tenant_b}

    # Duplicate (tms_key_hash, awb) for tenant A must be rejected.
    dup_awb = Shipment(
        tms_key_hash=tenant_a,
        awb="AWB-SHARED-001",
        ndr_id="NDR-002",
        brand_name="boAt",
        reason_code="COD_NOT_READY",
        attempt_no=1,
        payment_mode="COD",
        source="poll",
    )
    db_session.add(dup_awb)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()

    # Duplicate (tms_key_hash, ndr_id) for tenant A must also be rejected.
    dup_ndr = Shipment(
        tms_key_hash=tenant_a,
        awb="AWB-OTHER-002",
        ndr_id="NDR-001",
        brand_name="boAt",
        reason_code="COD_NOT_READY",
        attempt_no=1,
        payment_mode="COD",
        source="poll",
    )
    db_session.add(dup_ndr)
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_opt_out_scoped_per_tenant_and_phone_hash(db_session: AsyncSession) -> None:
    """Opt-out for tenant A must never hide or block tenant B for the same phone."""
    tenant_a = hash_tms_key("tms-opt-a")
    tenant_b = hash_tms_key("tms-opt-b")
    phone_h = hash_phone("9876543210")

    opt_a = OptOut(
        tms_key_hash=tenant_a,
        phone_hash=phone_h,
        awb="AWB-OPT-1",
        reason="STOP",
    )
    db_session.add(opt_a)
    await db_session.commit()

    found_a = await db_session.get(OptOut, (tenant_a, phone_h))
    found_b = await db_session.get(OptOut, (tenant_b, phone_h))
    assert found_a is not None
    assert found_a.reason == "STOP"
    assert found_b is None

    # Same phone can still opt out independently under tenant B.
    opt_b = OptOut(
        tms_key_hash=tenant_b,
        phone_hash=phone_h,
        awb="AWB-OPT-2",
        reason="STOP",
    )
    db_session.add(opt_b)
    await db_session.commit()

    assert await db_session.get(OptOut, (tenant_b, phone_h)) is not None


async def test_seed_default_brands_is_idempotent(db_session: AsyncSession) -> None:
    """Running seed_default_brands twice yields exactly the 10 brands + __default__."""
    assert len(DEFAULT_BRANDS) == 11

    await seed_default_brands(db_session)
    await db_session.commit()
    await seed_default_brands(db_session)
    await db_session.commit()

    count = await db_session.scalar(select(func.count()).select_from(BrandConfig))
    assert count == 11

    names = set((await db_session.scalars(select(BrandConfig.brand_name))).all())
    assert names == EXPECTED_BRAND_NAMES

    default_brand = await db_session.scalar(
        select(BrandConfig).where(BrandConfig.brand_name == "__default__")
    )
    assert default_brand is not None
    assert set(default_brand.languages) == {"en", "hi", "hinglish", "ta"}
    assert "reattempt" in default_brand.allowed_actions
    assert "address_update" in default_brand.allowed_actions
    assert "prepaid" in default_brand.allowed_actions
    assert "rto" in default_brand.allowed_actions


async def test_conversation_messages_timeline_ledger_and_bucket(
    db_session: AsyncSession,
) -> None:
    """Verify remaining tables, JSONB metadata, Numeric cost, Timestamptz, and checks."""
    tenant = hash_tms_key("tms-roundtrip")
    now = datetime.now(UTC)

    shipment = Shipment(
        tms_key_hash=tenant,
        awb="AWB-RT-100",
        ndr_id="NDR-RT-100",
        brand_name="Snitch",
        reason_code="FUTURE_DELIVERY_REQUESTED",
        attempt_no=1,
        attempted_at=now,
        payment_mode="COD",
        cod_amount=Decimal("799.00"),
        source="webhook",
    )
    db_session.add(shipment)
    await db_session.flush()

    conv = Conversation(
        shipment_id=shipment.id,
        tms_key_hash=tenant,
        awb=shipment.awb,
        state=ConversationState.AWAITING_CONFIRMATION.value,
        channel="eval",
        language=Language.HINGLISH.value,
        pending_action={"action": ActionType.REATTEMPT.value, "slot": "morning"},
        reminder_count=1,
        is_eval=True,
        llm_model="test:model",
        input_tokens=120,
        output_tokens=45,
        voice_seconds=0,
        estimated_cost_inr=Decimal("0.4250"),
    )
    db_session.add(conv)
    await db_session.flush()

    msg = Message(
        conversation_id=conv.id,
        direction="inbound",
        channel="chat",
        body_raw="kal morning de do",
        body_masked="kal morning de do",
        metadata_json={"lang_confidence": 0.92},
    )
    event = TimelineEvent(
        shipment_id=shipment.id,
        tms_key_hash=tenant,
        awb=shipment.awb,
        conversation_id=conv.id,
        actor=TimelineActor.AGENT.value,
        event_type="confirmation_requested",
        payload_masked={"action": "reattempt"},
    )
    ledger = IdempotencyLedger(
        idempotency_key=f"{tenant}:{shipment.awb}:{shipment.ndr_id}:reattempt:abc123",
        tms_key_hash=tenant,
        awb=shipment.awb,
        action=ActionType.REATTEMPT.value,
        request_payload={"date": "2026-12-26", "slot": "morning"},
        status=IdempotencyStatus.PENDING.value,
        attempts=1,
    )
    bucket = RateLimitBucket(
        tms_key_hash=tenant,
        tokens=27.0,
        refill_at=now,
    )
    db_session.add_all([msg, event, ledger, bucket])
    await db_session.commit()

    await db_session.refresh(conv)
    assert conv.estimated_cost_inr == Decimal("0.4250")
    assert conv.created_at.tzinfo is not None

    loaded_msg = await db_session.get(Message, msg.id)
    assert loaded_msg is not None
    assert loaded_msg.metadata_json == {"lang_confidence": 0.92}

    loaded_ledger = await db_session.get(IdempotencyLedger, ledger.idempotency_key)
    assert loaded_ledger is not None
    assert loaded_ledger.status == IdempotencyStatus.PENDING.value

    loaded_bucket = await db_session.get(RateLimitBucket, tenant)
    assert loaded_bucket is not None
    assert loaded_bucket.tokens == 27.0

    # At most 1 reminder invariant enforced at DB level.
    conv.reminder_count = 2
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
