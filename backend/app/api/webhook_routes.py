"""TMS webhook ingestion and reusable idempotent shipment upsert helpers."""

import hashlib
import hmac
import json
import logging
import secrets
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import ValidationError
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_app_settings, get_orchestrator, get_ws_manager
from app.core.crypto import encrypt_secret, hash_phone, hash_tms_key
from app.core.db import get_db
from app.core.logging import scrub_pii
from app.messaging.providers import ingest_channel
from app.models.schema import Shipment
from app.services.ingest_limits import count_open_conversations
from app.tms.schemas import TmsNdrEvent, TmsShipment

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def mask_customer_name(name: str | None) -> str | None:
    """Mask customer name locally so Ops UI never needs plaintext names by default."""
    if not name or not name.strip():
        return None
    parts = [part for part in name.strip().split() if part]
    masked = " ".join(f"{part[0]}***" if len(part) > 1 else "*" for part in parts)
    return masked[:128] or None


def _extract_event_pii(event: TmsNdrEvent) -> tuple[str | None, str | None, str | None, str | None, str | None, str | None]:
    """Extract (name, phone, email, address_line1, city, pincode) from flat or nested fields."""
    extra = event.model_extra or {}
    customer_obj = extra.get("customer") if isinstance(extra.get("customer"), dict) else {}
    address_obj = extra.get("address") if isinstance(extra.get("address"), dict) else {}

    name = event.customer_name or customer_obj.get("name") or customer_obj.get("full_name")
    phone = event.customer_phone or customer_obj.get("phone") or customer_obj.get("mobile")
    email = extra.get("customer_email") or extra.get("email") or customer_obj.get("email")
    line1 = event.address_line1 or address_obj.get("line1") or address_obj.get("street")
    city = event.city or address_obj.get("city")
    pincode = event.pincode or address_obj.get("pincode") or address_obj.get("pin")

    return (
        str(name).strip() if name else None,
        str(phone).strip() if phone else None,
        str(email).strip() if email else None,
        str(line1).strip() if line1 else None,
        str(city).strip() if city else None,
        str(pincode).strip() if pincode else None,
    )


def _is_valid_opt_out_phone(phone: str | None) -> bool:
    """Reject placeholder/malformed phones (e.g. '0000000000') from shared opt-out hashing."""
    if not phone:
        return False
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 8:
        return False
    if len(set(digits)) == 1:
        return False
    return True


def build_shipment_values(
    event: TmsNdrEvent,
    tms_key_hash: str,
    *,
    source: str,
    encryption_key: str,
    tms_api_key: str | None = None,
) -> dict[str, Any]:
    """Build encrypted, tenant-scoped Shipment column values from a TmsNdrEvent."""
    name, phone, email, line1, city, pincode = _extract_event_pii(event)

    pii_dict: dict[str, str] = {}
    if name:
        pii_dict["customer_name"] = name
    if phone:
        pii_dict["customer_phone"] = phone
    if email:
        pii_dict["customer_email"] = email

    customer_pii_enc: str | None = None
    address_line1_enc: str | None = None
    tms_key_ref: str | None = None

    if encryption_key:
        if pii_dict:
            customer_pii_enc = encrypt_secret(json.dumps(pii_dict), encryption_key)
        if line1:
            address_line1_enc = encrypt_secret(line1, encryption_key)
        if tms_api_key:
            tms_key_ref = encrypt_secret(tms_api_key, encryption_key)

    return {
        "tms_key_hash": tms_key_hash,
        "awb": event.awb,
        "ndr_id": event.ndr_id,
        "brand_name": event.brand_name or "Unknown",
        "reason_code": event.reason_code,
        "attempt_no": event.attempt_no,
        "attempted_at": event.attempted_at,
        "payment_mode": event.payment_mode or "COD",
        "cod_amount": event.cod_amount,
        "courier_remark": event.courier_remark,
        "customer_name_masked": mask_customer_name(name),
        "customer_pii_enc": customer_pii_enc,
        "customer_phone_hash": hash_phone(phone) if _is_valid_opt_out_phone(phone) else None,
        "city": city,
        "pincode": pincode,
        "address_line1_enc": address_line1_enc,
        "preferred_language": event.preferred_language,
        "item_summary": event.item_summary,
        "tms_status": event.status or "open",
        "source": source,
        "tms_key_ref": tms_key_ref,
    }


def _reason_from_shipment(tms_shipment: TmsShipment) -> str:
    """Resolve the NDR reason: the live shipment only carries it on ``DELIVERY_FAILED``."""
    if tms_shipment.reason_code:
        return tms_shipment.reason_code
    for entry in reversed(tms_shipment.timeline):
        detail = entry.get("detail")
        if entry.get("event") == "DELIVERY_FAILED" and isinstance(detail, str) and detail.strip():
            return detail.strip()
    logger.warning("shipment_fallback_reason_unknown awb=%s", tms_shipment.awb)
    return "CUSTOMER_NOT_REACHABLE"


def ndr_event_from_shipment(tms_shipment: TmsShipment) -> TmsNdrEvent:
    """Construct a TmsNdrEvent fallback from GET /v1/shipments/{awb} metadata."""
    extra = dict(tms_shipment.model_extra or {})
    return TmsNdrEvent(
        ndr_id=tms_shipment.ndr_id or f"NDR-{tms_shipment.awb}",
        awb=tms_shipment.awb,
        brand_name=tms_shipment.brand_name or "Unknown",
        reason_code=_reason_from_shipment(tms_shipment),
        attempt_no=tms_shipment.attempt_no,
        payment_mode=tms_shipment.payment_mode or "COD",
        cod_amount=tms_shipment.cod_amount,
        customer_name=tms_shipment.customer_name,
        customer_phone=tms_shipment.customer_phone,
        city=tms_shipment.city,
        pincode=tms_shipment.pincode,
        address_line1=tms_shipment.address_line1,
        preferred_language=tms_shipment.preferred_language,
        item_summary=tms_shipment.item_summary,
        status=tms_shipment.status or "open",
        **extra,
    )


async def ingest_shipment_from_ndr(
    session: AsyncSession,
    event: TmsNdrEvent,
    tms_key_hash: str,
    *,
    source: str = "poll",
    encryption_key: str = "",
    tms_api_key: str | None = None,
) -> tuple[Shipment, bool]:
    """Insert a shipment idempotently with ON CONFLICT DO NOTHING across both unique keys.

    Returns ``(shipment, created)`` where ``created`` is ``True`` only when a new
    row was inserted (deduping webhooks against polls and retries).
    """
    values = build_shipment_values(
        event,
        tms_key_hash,
        source=source,
        encryption_key=encryption_key,
        tms_api_key=tms_api_key,
    )
    stmt = pg_insert(Shipment).values(**values).on_conflict_do_nothing().returning(Shipment.id)
    inserted_id = (await session.execute(stmt)).scalar_one_or_none()
    if inserted_id is not None:
        shipment = await session.get(Shipment, inserted_id)
        assert shipment is not None
        return shipment, True

    existing = (
        await session.execute(
            select(Shipment).where(
                Shipment.tms_key_hash == tms_key_hash,
                (Shipment.ndr_id == event.ndr_id) | (Shipment.awb == event.awb),
            )
        )
    ).scalars().first()
    if existing is None:
        raise RuntimeError(f"Deduplicated shipment not found for awb={event.awb}")
    return existing, False


def eval_phone_hash(awb: str) -> str:
    """Opt-out hash for an eval shipment, unique per AWB and the same on every restart.

    Every sandbox-created NDR has the same phone, so hashing the real one would let a
    STOP in one eval conversation silence all later ones. It must not be random: a
    restarted conversation has to stay blocked after a STOP.
    """
    return hashlib.sha256(f"eval-phone:{awb}".encode("utf-8")).hexdigest()


async def upsert_eval_shipment(
    session: AsyncSession,
    event: TmsNdrEvent,
    tms_key_hash: str,
    *,
    encryption_key: str,
    tms_api_key: str,
) -> Shipment:
    """Atomically upsert an eval shipment on (tms_key_hash, awb), guarding ndr_id conflicts.

    A row created by real ingestion keeps its ``source`` and its real phone hash, so an
    eval run can never detach a real customer from their opt-out.
    """
    values = build_shipment_values(
        event,
        tms_key_hash,
        source="eval",
        encryption_key=encryption_key,
        tms_api_key=tms_api_key,
    )
    synthetic_hash = eval_phone_hash(event.awb)
    values["customer_phone_hash"] = synthetic_hash
    update_cols = {
        k: v
        for k, v in values.items()
        if k not in {"tms_key_hash", "awb", "source", "customer_phone_hash"}
    }

    try:
        async with session.begin_nested():
            stmt = (
                pg_insert(Shipment)
                .values(**values)
                .on_conflict_do_update(
                    index_elements=["tms_key_hash", "awb"],
                    set_={
                        **update_cols,
                        "customer_phone_hash": case(
                            (Shipment.source == "eval", synthetic_hash),
                            else_=func.coalesce(Shipment.customer_phone_hash, synthetic_hash),
                        ),
                    },
                )
                .returning(Shipment.id)
            )
            shipment_id = (await session.execute(stmt)).scalar_one()
    except IntegrityError:
        existing = (
            await session.execute(
                select(Shipment).where(
                    Shipment.tms_key_hash == tms_key_hash,
                    (Shipment.ndr_id == event.ndr_id) | (Shipment.awb == event.awb),
                )
            )
        ).scalars().first()
        if existing is None:
            raise
        for key, val in update_cols.items():
            if key != "ndr_id":
                setattr(existing, key, val)
        if existing.source == "eval" or not existing.customer_phone_hash:
            existing.customer_phone_hash = synthetic_hash
        await session.flush()
        return existing

    shipment = await session.get(Shipment, shipment_id)
    assert shipment is not None
    return shipment


def webhook_path_token(secret: str) -> str:
    """Derive the unguessable callback path segment from ``TMS_WEBHOOK_SECRET``.

    ``POST /v1/webhooks`` accepts only a URL, so the TMS cannot be given a header to send.
    Deriving the segment keeps the secret itself out of the TMS and of proxy logs.
    """
    return hmac.new(secret.encode("utf-8"), b"tms-webhook-path", hashlib.sha256).hexdigest()


def _describe_keys(payload: dict[str, Any]) -> str:
    """Key names only: enough to learn an unknown shape without logging customer data."""
    return scrub_pii(",".join(sorted(str(key)[:40] for key in payload)[:20]))


@router.post("/tms")
async def receive_tms_webhook(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Receive TMS NDR webhook events with optional X-Webhook-Secret validation."""
    settings = get_app_settings(request)
    expected_secret = settings.TMS_WEBHOOK_SECRET.strip()
    if expected_secret:
        provided_secret = request.headers.get("x-webhook-secret", "")
        if not provided_secret or not secrets.compare_digest(
            provided_secret.encode("utf-8"), expected_secret.encode("utf-8")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid webhook secret",
            )
    return await _ingest_webhook(request, session)


@router.post("/tms/{token}")
async def receive_tms_webhook_at_secret_path(
    token: str,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Receive TMS deliveries at the URL the worker registers, authenticated by its path."""
    secret = get_app_settings(request).TMS_WEBHOOK_SECRET.strip()
    if not secret or not secrets.compare_digest(
        token.encode("utf-8"), webhook_path_token(secret).encode("utf-8")
    ):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return await _ingest_webhook(request, session)


async def _ingest_webhook(request: Request, session: AsyncSession) -> dict[str, Any]:
    settings = get_app_settings(request)
    try:
        raw_payload = await request.json()
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid JSON payload",
        ) from exc

    if not isinstance(raw_payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object",
        )

    event_data = raw_payload.get("data") if isinstance(raw_payload.get("data"), dict) else raw_payload
    try:
        event = TmsNdrEvent.model_validate(event_data)
    except ValidationError as exc:
        logger.warning(
            "tms_webhook_payload_unrecognised keys=%s data_keys=%s",
            _describe_keys(raw_payload),
            _describe_keys(event_data) if event_data is not raw_payload else "",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Invalid NDR webhook payload",
        ) from exc

    tms_api_key = settings.TMS_API_KEY.strip()
    tms_key_hash = hash_tms_key(tms_api_key) if tms_api_key else "default"

    open_count = await count_open_conversations(session, tms_key_hash, settings)
    if open_count >= settings.MAX_OPEN_CONVERSATIONS:
        already_ingested = (
            await session.execute(
                select(Shipment.id).where(
                    Shipment.tms_key_hash == tms_key_hash,
                    (Shipment.ndr_id == event.ndr_id) | (Shipment.awb == event.awb),
                )
            )
        ).first()
        if already_ingested is None:
            # Store nothing: polling opens it once a slot is free.
            logger.info(
                "tms_webhook_held_back awb=%s tms_key_hash=%s open_cap=%d",
                event.awb,
                tms_key_hash,
                settings.MAX_OPEN_CONVERSATIONS,
            )
            return {"ok": True, "deduped": False, "held": True, "awb": event.awb}

    shipment, created = await ingest_shipment_from_ndr(
        session,
        event,
        tms_key_hash,
        source="webhook",
        encryption_key=settings.DATA_ENCRYPTION_KEY,
    )
    if not created:
        await session.commit()
        return {"ok": True, "deduped": True, "awb": shipment.awb}

    await session.flush()
    orchestrator = get_orchestrator(request)
    conv, _ = await orchestrator.start_conversation(
        session,
        shipment,
        channel=ingest_channel(settings, shipment),
        is_eval=False,
    )

    ws_manager = get_ws_manager(request)
    if ws_manager is not None:
        await ws_manager.broadcast(
            {
                "event": "conversation_created",
                "conversation_id": str(conv.id),
                "awb": shipment.awb,
                "brand_name": shipment.brand_name,
                "state": conv.state,
                "channel": conv.channel,
            }
        )

    logger.info(
        "tms_webhook_ingested awb=%s tms_key_hash=%s conv_id=%s",
        shipment.awb,
        tms_key_hash,
        conv.id,
    )
    return {
        "ok": True,
        "deduped": False,
        "awb": shipment.awb,
        "conversation_id": str(conv.id),
    }
