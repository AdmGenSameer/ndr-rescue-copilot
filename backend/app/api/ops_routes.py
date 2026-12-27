"""Ops Console, brand configuration, metrics, timeline, and eval report endpoints."""

from datetime import UTC, datetime
import json
import logging
import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.address_parser import parse_address_locally, redact_for_llm
from app.agent.validators import (
    is_valid_pincode_format,
    resolve_reattempt_date,
    validate_slot,
)
from app.api.auth import (
    get_app_settings,
    get_orchestrator,
    get_ws_manager,
    open_tms_client,
    parse_uuid_or_404,
    require_ops_auth,
)
from app.core.crypto import decrypt_secret
from app.core.db import get_db
from app.core.logging import scrub_pii
from app.messaging.inbound import session_factory_for
from app.messaging.outbound import deliver_conversation
from app.messaging.providers import enabled_providers
from app.models.schema import (
    BrandConfig,
    Conversation,
    ConversationState,
    IdempotencyLedger,
    IdempotencyStatus,
    Message,
    MessageDelivery,
    OptOut,
    Shipment,
    TimelineActor,
    TimelineEvent,
)
from app.services.attention import attention_conditions
from app.services.brands import get_brand_config
from app.services.orchestrator import decrypt_shipment_pii
from app.tms.client import TmsError
from app.tms.writeback import (
    TmsRetryRefused,
    TmsWritePermanentError,
    TmsWriteUnknownOutcomeError,
    execute_idempotent_write,
    execute_reattempt_over_return,
    retry_or_reconcile_write,
    unsettled_writes,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api",
    tags=["ops"],
    dependencies=[Depends(require_ops_auth)],
)

_VALID_ACTIONS = frozenset({"reattempt", "address_update", "prepaid", "rto"})
_VALID_LANGUAGES = frozenset({"en", "hi", "hinglish", "ta"})
_TERMINAL_STATES = (
    ConversationState.RESOLVED.value,
    ConversationState.RTO_CONFIRMED.value,
    ConversationState.OPTED_OUT.value,
    ConversationState.CLOSED_POLITE.value,
)
_RESCUE_ACTIONS = ("reattempt", "address_update", "prepaid")


class TakeoverRequest(BaseModel):
    """Optional payload for POST /api/conversations/{id}/takeover."""

    actor: str = Field(default="ops", min_length=1, max_length=128)


class OpsReplyRequest(BaseModel):
    """Manual ops reply body."""

    text: str = Field(min_length=1, max_length=4000)


class OpsWritebackRequest(BaseModel):
    """Validated manual ops booking/outcome request (plan task 5.1)."""

    action: Literal["reattempt", "address_update", "prepaid", "rto"]
    date: str | None = None
    slot: str | None = None
    note: str | None = Field(default=None, max_length=255)
    line1: str | None = Field(default=None, max_length=255)
    landmark: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=128)
    pincode: str | None = None
    reason: str | None = Field(default=None, max_length=255)
    # The TMS accepts a re-attempt after a return and drops the return, so the desk must mean it.
    override_return: bool = False


class OpsRetryWriteRequest(BaseModel):
    """Optional overrides for POST /api/conversations/{id}/retry-write (plan task 5.2)."""

    idempotency_key: str | None = Field(default=None, max_length=255)
    line1: str | None = Field(default=None, max_length=255)
    landmark: str | None = Field(default=None, max_length=255)
    city: str | None = Field(default=None, max_length=128)
    note: str | None = Field(default=None, max_length=255)


class BrandConfigUpdate(BaseModel):
    """Validated payload for PUT /api/brands/{brand_name}."""

    tone: str | None = Field(default=None, min_length=1, max_length=64)
    allowed_actions: list[str] | None = None
    languages: list[str] | None = None
    escalation_contact: str | None = Field(default=None, max_length=255)

    @field_validator("allowed_actions")
    @classmethod
    def _validate_actions(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [str(item).strip().lower() for item in value if str(item).strip()]
        if not cleaned:
            raise ValueError("allowed_actions must not be empty")
        invalid = [item for item in cleaned if item not in _VALID_ACTIONS]
        if invalid:
            raise ValueError(f"Invalid allowed_actions: {invalid}")
        return list(dict.fromkeys(cleaned))

    @field_validator("languages")
    @classmethod
    def _validate_languages(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [str(item).strip().lower() for item in value if str(item).strip()]
        if not cleaned:
            raise ValueError("languages must not be empty")
        invalid = [item for item in cleaned if item not in _VALID_LANGUAGES]
        if invalid:
            raise ValueError(f"Invalid languages: {invalid}")
        return list(dict.fromkeys(cleaned))


def _serialize_brand(brand: BrandConfig) -> dict[str, Any]:
    return {
        "id": str(brand.id),
        "brand_name": brand.brand_name,
        "tone": brand.tone,
        "allowed_actions": list(brand.allowed_actions or []),
        "languages": list(brand.languages or []),
        "escalation_contact": brand.escalation_contact,
        "updated_at": brand.updated_at.isoformat() if brand.updated_at else None,
    }


def _serialize_safe_shipment(shipment: Shipment) -> dict[str, Any]:
    """Serialize shipment without encrypted blobs or secret key references."""
    return {
        "id": str(shipment.id),
        "tms_key_hash": shipment.tms_key_hash,
        "awb": shipment.awb,
        "ndr_id": shipment.ndr_id,
        "brand_name": shipment.brand_name,
        "reason_code": shipment.reason_code,
        "attempt_no": shipment.attempt_no,
        "attempted_at": shipment.attempted_at.isoformat() if shipment.attempted_at else None,
        "payment_mode": shipment.payment_mode,
        "cod_amount": float(shipment.cod_amount) if shipment.cod_amount is not None else None,
        "courier_remark": scrub_pii(shipment.courier_remark) if shipment.courier_remark else None,
        "customer_name_masked": shipment.customer_name_masked,
        "city": shipment.city,
        "pincode": shipment.pincode,
        "preferred_language": shipment.preferred_language,
        "item_summary": shipment.item_summary,
        "tms_status": shipment.tms_status,
        "source": shipment.source,
        "created_at": shipment.created_at.isoformat() if shipment.created_at else None,
        "updated_at": shipment.updated_at.isoformat() if shipment.updated_at else None,
    }


def _serialize_timeline_event(event: TimelineEvent) -> dict[str, Any]:
    return {
        "id": str(event.id),
        "shipment_id": str(event.shipment_id),
        "tms_key_hash": event.tms_key_hash,
        "awb": event.awb,
        "conversation_id": str(event.conversation_id) if event.conversation_id else None,
        "actor": event.actor,
        "event_type": event.event_type,
        "payload_masked": event.payload_masked or {},
        "created_at": event.created_at.isoformat() if event.created_at else None,
    }


def _mask_pending_action(pending: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(pending, dict):
        return None
    masked: dict[str, Any] = {}
    for key, val in pending.items():
        if key in {"line1", "landmark", "note"} and val:
            masked[key] = "[REDACTED]"
        elif isinstance(val, dict):
            masked[key] = _mask_pending_action(val)
        elif isinstance(val, str):
            masked[key] = scrub_pii(val)
        else:
            masked[key] = val
    return masked


def _serialize_conversation_summary(
    conv: Conversation,
    shipment: Shipment,
    preview_masked: str | None = None,
) -> dict[str, Any]:
    return {
        "id": str(conv.id),
        "shipment_id": str(conv.shipment_id),
        "tms_key_hash": conv.tms_key_hash,
        "awb": conv.awb,
        "brand_name": shipment.brand_name,
        "reason_code": shipment.reason_code,
        "city": shipment.city,
        "pincode": shipment.pincode,
        "customer_name_masked": shipment.customer_name_masked,
        "state": conv.state,
        "channel": conv.channel,
        "language": conv.language,
        "final_action": conv.final_action,
        "pending_action": _mask_pending_action(conv.pending_action),
        "reminder_count": conv.reminder_count,
        "taken_over_by": conv.taken_over_by,
        "is_eval": conv.is_eval,
        "opted_out": conv.opted_out,
        "input_tokens": conv.input_tokens,
        "output_tokens": conv.output_tokens,
        "voice_seconds": conv.voice_seconds,
        "estimated_cost_inr": float(conv.estimated_cost_inr or 0),
        "preview_masked": preview_masked or "",
        "resolved_at": conv.resolved_at.isoformat() if conv.resolved_at else None,
        "created_at": conv.created_at.isoformat() if conv.created_at else None,
        "updated_at": conv.updated_at.isoformat() if conv.updated_at else None,
    }


def _serialize_delivery(row: MessageDelivery | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {"provider": row.provider, "status": row.status, "error_code": row.error_code}


async def _is_phone_opted_out(
    session: AsyncSession,
    tms_key_hash: str,
    phone_hash: str | None,
) -> bool:
    if not phone_hash:
        return False
    row = (
        await session.execute(
            select(OptOut.tms_key_hash).where(
                OptOut.tms_key_hash == tms_key_hash,
                OptOut.phone_hash == phone_hash,
            )
        )
    ).scalar_one_or_none()
    return row is not None


async def _broadcast(request: Request, event: dict[str, Any]) -> None:
    ws_manager = get_ws_manager(request)
    if ws_manager is not None:
        await ws_manager.broadcast(event)


def _resolve_eval_report_path() -> Path:
    configured = os.getenv("EVAL_REPORT_PATH", "").strip()
    if configured:
        return Path(configured)
    return Path(__file__).resolve().parents[3] / "eval" / "latest_report.json"


@router.get("/conversations")
async def list_conversations(
    request: Request,
    state: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    language: str | None = Query(default=None),
    brand: str | None = Query(default=None),
    channel: str | None = Query(default=None),
    q: str | None = Query(default=None),
    include_eval: bool | None = Query(default=None),
    attention: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """List conversations with filtering, pagination, and masked message preview.

    ``attention=true`` keeps only chats that need a person; ``attention_total`` counts them
    under the other filters either way.
    """
    filters = []
    if state:
        filters.append(Conversation.state == state.strip())
    if reason_code:
        filters.append(Shipment.reason_code == reason_code.strip())
    if language:
        filters.append(Conversation.language == language.strip())
    if brand:
        filters.append(Shipment.brand_name == brand.strip())
    if channel:
        filters.append(Conversation.channel == channel.strip())
    if q and q.strip():
        filters.append(Conversation.awb.ilike(f"%{q.strip()}%"))
    if include_eval is False:
        filters.append(Conversation.is_eval.is_(False))

    reasons = await attention_conditions(session, get_app_settings(request))
    needs_attention = or_(*reasons.values())
    total, attention_total = (
        await session.execute(
            select(
                func.count(Conversation.id),
                func.count(Conversation.id).filter(needs_attention),
            )
            .join(Shipment, Conversation.shipment_id == Shipment.id)
            .where(*filters)
        )
    ).one()
    if attention:
        filters.append(needs_attention)
        total = attention_total

    preview_sq = (
        select(Message.body_masked)
        .where(Message.conversation_id == Conversation.id)
        .order_by(Message.created_at.desc(), Message.id.desc())
        .limit(1)
        .correlate(Conversation)
        .scalar_subquery()
    )

    stmt = (
        select(
            Conversation,
            Shipment,
            preview_sq.label("preview_masked"),
            *(condition.label(name) for name, condition in reasons.items()),
        )
        .join(Shipment, Conversation.shipment_id == Shipment.id)
        .where(*filters)
        # The id settles ties, or a row could show on two pages or on none.
        .order_by(
            Conversation.updated_at.desc(), Conversation.created_at.desc(), Conversation.id.desc()
        )
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(stmt)).all()
    items = [
        {
            **_serialize_conversation_summary(conv, shipment, preview),
            "attention_reasons": [name for name, hit in zip(reasons, hits) if hit],
        }
        for conv, shipment, preview, *hits in rows
    ]
    return {
        "items": items,
        "total": total,
        "attention_total": attention_total,
        "limit": limit,
        "offset": offset,
    }


def _resolve_tenant_tms_key(request: Request, shipment: Shipment) -> str:
    """Resolve decrypted tenant TMS API key for a shipment or raise HTTP 503/500."""
    settings = get_app_settings(request)
    if shipment.tms_key_ref:
        if not settings.DATA_ENCRYPTION_KEY:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Server encryption key is not configured",
            )
        try:
            tenant_api_key = decrypt_secret(shipment.tms_key_ref, settings.DATA_ENCRYPTION_KEY)
        except Exception as exc:
            logger.error("ops_tms_key_decrypt_failed awb=%s", shipment.awb)
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Unable to decrypt tenant TMS credentials",
            ) from exc
    else:
        tenant_api_key = settings.TMS_API_KEY.strip()
    if not tenant_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="TMS API key is not configured for this conversation",
        )
    return tenant_api_key


def _date_refusal(error: str | None) -> str:
    """Put a ``resolve_reattempt_date`` refusal into words for the operator."""
    code, _, rest = (error or "").partition(":")
    suggested = rest.partition("suggested=")[2]
    text = {
        "sunday_not_allowed": "There are no Sunday deliveries",
        "date_out_of_range": "The date must be within the next 3 days",
    }.get(code, "Choose a valid re-attempt date")
    return f"{text}; the nearest allowed date is {suggested}" if suggested else text


def _endpoint_for_action(awb: str, action: str) -> str:
    encoded_awb = quote(awb, safe="")
    if action == "reattempt":
        return f"/v1/shipments/{encoded_awb}/reattempt"
    if action == "address_update":
        return f"/v1/shipments/{encoded_awb}/address"
    if action == "prepaid":
        return f"/v1/shipments/{encoded_awb}/payment-mode"
    if action == "rto":
        return f"/v1/shipments/{encoded_awb}/rto"
    if action == "opt_out":
        return f"/v1/shipments/{encoded_awb}/opt-out"
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail=f"Unsupported action: {action}",
    )


@router.get("/conversations/{conversation_id}")
async def get_conversation_detail(
    conversation_id: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return full Ops Console detail including raw/masked messages and timeline."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = await session.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    shipment = await session.get(Shipment, conv.shipment_id)
    if shipment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )

    messages = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
    ).scalars().all()

    timeline = (
        await session.execute(
            select(TimelineEvent)
            .where(TimelineEvent.shipment_id == shipment.id)
            .order_by(TimelineEvent.created_at.asc(), TimelineEvent.id.asc())
        )
    ).scalars().all()

    deliveries = {
        row.message_id: row
        for row in (
            await session.execute(
                select(MessageDelivery).where(MessageDelivery.conversation_id == conv.id)
            )
        ).scalars()
    }

    detail = _serialize_conversation_summary(conv, shipment)
    detail["llm_model"] = conv.llm_model
    detail["shipment"] = _serialize_safe_shipment(shipment)
    detail["messages"] = [
        {
            "id": str(m.id),
            "direction": m.direction,
            "channel": m.channel,
            "body_raw": m.body_raw,
            "body_masked": m.body_masked,
            "metadata": m.metadata_json or {},
            "delivery": _serialize_delivery(deliveries.get(m.id)),
            "created_at": m.created_at.isoformat() if m.created_at else None,
        }
        for m in messages
    ]
    detail["timeline_events"] = [_serialize_timeline_event(e) for e in timeline]
    unknown_rows = await unsettled_writes(session, shipment)
    detail["unknown_writes"] = [
        {
            "idempotency_key": row.idempotency_key,
            "action": row.action,
            "status": row.status,
            "attempts": row.attempts,
            "request_payload": _mask_pending_action(row.request_payload),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }
        for row in unknown_rows
    ]
    return detail


@router.post("/conversations/{conversation_id}/takeover")
async def takeover_conversation(
    conversation_id: str,
    request: Request,
    body: TakeoverRequest = Body(default_factory=TakeoverRequest),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Transfer conversation control to a human operator and cancel silence timers."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    if conv.opted_out or conv.state == ConversationState.OPTED_OUT.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation is opted out",
        )

    actor = body.actor.strip() or "ops"
    conv.state = ConversationState.HUMAN_TAKEOVER.value
    conv.taken_over_by = actor
    conv.next_reminder_at = None
    conv.next_voice_at = None

    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.OPS.value,
            event_type="human_takeover",
            payload_masked={"taken_over_by": actor},
        )
    )
    await session.commit()

    await _broadcast(
        request,
        {
            "event": "conversation_updated",
            "action": "takeover",
            "conversation_id": str(conv.id),
            "awb": conv.awb,
            "state": conv.state,
            "taken_over_by": actor,
        },
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "state": conv.state,
        "taken_over_by": conv.taken_over_by,
    }


@router.post("/conversations/{conversation_id}/release")
async def release_conversation(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Release conversation back to the automated agent unless opted out."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    shipment = await session.get(Shipment, conv.shipment_id)
    if (
        conv.opted_out
        or conv.state == ConversationState.OPTED_OUT.value
        or (
            shipment is not None
            and await _is_phone_opted_out(
                session, conv.tms_key_hash, shipment.customer_phone_hash
            )
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot release an opted-out conversation",
        )

    conv.state = ConversationState.AWAITING_REPLY.value
    conv.taken_over_by = None
    # The desk may have agreed something else meanwhile, so a "yes" must not reach an old
    # proposal. A write with an unknown outcome stays visible until it is settled.
    if (conv.pending_action or {}).get("action") != "ops_reconcile":
        conv.pending_action = None
        # A chat with a written order has no question open, so it goes back to settled.
        if conv.final_action in _VALID_ACTIONS:
            conv.state = (
                ConversationState.RTO_CONFIRMED.value
                if conv.final_action == "rto"
                else ConversationState.RESOLVED.value
            )

    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.OPS.value,
            event_type="human_release",
            payload_masked={},
        )
    )
    await session.commit()

    await _broadcast(
        request,
        {
            "event": "conversation_updated",
            "action": "release",
            "conversation_id": str(conv.id),
            "awb": conv.awb,
            "state": conv.state,
        },
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "state": conv.state,
    }


@router.post("/conversations/{conversation_id}/reply")
async def ops_reply_conversation(
    conversation_id: str,
    body: OpsReplyRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Send a manual operator reply unless the customer has opted out."""
    text = body.text.strip()
    if not text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Reply text must not be empty",
        )

    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    shipment = await session.get(Shipment, conv.shipment_id)
    if (
        conv.opted_out
        or conv.state == ConversationState.OPTED_OUT.value
        or (
            shipment is not None
            and await _is_phone_opted_out(
                session, conv.tms_key_hash, shipment.customer_phone_hash
            )
        )
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Customer has opted out; outbound messages are blocked",
        )

    now = datetime.now(UTC)
    # The masked text is replayed to the model as history once the chat is released.
    name, address = (
        decrypt_shipment_pii(shipment, get_app_settings(request).DATA_ENCRYPTION_KEY)
        if shipment is not None
        else ("", "")
    )
    masked = redact_for_llm(text, name, address, parse_address_locally(text))
    msg = Message(
        conversation_id=conv.id,
        direction="outbound",
        channel="ops",
        body_raw=text,
        body_masked=masked,
        metadata_json={"source": "ops_console"},
    )
    session.add(msg)
    conv.last_agent_at = now
    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.OPS.value,
            event_type="message_sent",
            payload_masked={"channel": "ops", "text_masked": masked},
        )
    )
    await session.commit()

    settings = get_app_settings(request)
    if conv.channel in enabled_providers(settings):
        # Sent while the operator waits, so a refusal shows right away.
        await deliver_conversation(session_factory_for(request.app), settings, conv.id)
    delivery = (
        await session.execute(
            select(MessageDelivery).where(MessageDelivery.message_id == msg.id)
        )
    ).scalar_one_or_none()

    await _broadcast(
        request,
        {
            "event": "conversation_updated",
            "action": "ops_reply",
            "conversation_id": str(conv.id),
            "awb": conv.awb,
            "state": conv.state,
        },
    )
    return {
        "ok": True,
        "message": {
            "id": str(msg.id),
            "direction": msg.direction,
            "channel": msg.channel,
            "body_raw": msg.body_raw,
            "body_masked": msg.body_masked,
            "delivery": _serialize_delivery(delivery),
            "created_at": msg.created_at.isoformat() if msg.created_at else now.isoformat(),
        },
    }


@router.post("/conversations/{conversation_id}/writeback")
async def ops_writeback_conversation(
    conversation_id: str,
    body: OpsWritebackRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Execute a validated manual TMS write-back during HUMAN_TAKEOVER (plan task 5.1)."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = await session.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    shipment = await session.get(Shipment, conv.shipment_id)
    if shipment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )
    if conv.opted_out or conv.state == ConversationState.OPTED_OUT.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Conversation is opted out",
        )
    if conv.state != ConversationState.HUMAN_TAKEOVER.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Take over the conversation before submitting a manual booking",
        )

    brand = await get_brand_config(session, shipment.brand_name)
    allowed_actions = [str(a).strip().lower() for a in (brand.allowed_actions or [])]
    action = body.action
    if action not in allowed_actions:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Action '{action}' is not allowed for brand {shipment.brand_name}",
        )

    endpoint = _endpoint_for_action(shipment.awb, action)
    tenant_api_key = _resolve_tenant_tms_key(request, shipment)
    now = datetime.now(UTC)

    payload: dict[str, Any]
    if action == "reattempt":
        resolved_date, err = resolve_reattempt_date(None, (body.date or "").strip(), now_utc=now)
        if err is not None or resolved_date is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=_date_refusal(err),
            )
        valid_slot = validate_slot(body.slot)
        if valid_slot is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Slot must be morning, afternoon, or evening",
            )
        payload = {
            "date": resolved_date.isoformat(),
            "slot": valid_slot,
            "note": (body.note or "").strip(),
        }
    elif action == "address_update":
        clean_pin = (body.pincode or "").strip()
        if not is_valid_pincode_format(clean_pin):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Pincode must be exactly 6 digits",
            )
        clean_line1 = (body.line1 or "").strip()
        if not clean_line1:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Street address (line1) is required",
            )
        async with open_tms_client(request, tenant_api_key) as tms_client:
            try:
                pin_result = await tms_client.check_pincode(clean_pin)
            except TmsError as exc:
                if exc.status_code == 404:
                    raise HTTPException(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        detail=f"Pincode {clean_pin} is not serviceable",
                    ) from exc
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Could not verify pincode with TMS right now; please try again",
                ) from exc
        if not pin_result.serviceable:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Pincode {clean_pin} is not serviceable",
            )
        city = (body.city or "").strip() or pin_result.city or ""
        if not city:
            # The TMS keeps the old city when none is sent, which is wrong for a new area.
            if clean_pin != (shipment.pincode or ""):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Enter the city for the new pincode",
                )
            city = shipment.city or ""
        payload = {
            "line1": clean_line1,
            "landmark": (body.landmark or "").strip(),
            "city": city,
            "pincode": clean_pin,
        }
    elif action == "prepaid":
        payload = {"mode": "prepaid"}
    else:
        payload = {"reason": (body.reason or "").strip() or "ops_confirmed"}

    # Ensure no open transaction lock is held before writing to TMS.
    await session.commit()

    async with open_tms_client(request, tenant_api_key) as tms_client:
        returning = False
        if action != "rto":
            try:
                remote = await tms_client.get_shipment(shipment.awb)
            except TmsError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail="Could not read the shipment from the TMS, so nothing was sent; please try again",
                ) from exc
            returning = remote.status.strip().upper() == "RTO_CONFIRMED"
            if returning and action != "reattempt":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This shipment is being returned; book a re-attempt first",
                )
            if returning and not body.override_return:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail={
                        "code": "return_in_progress",
                        "message": "This shipment is being returned, so nothing was sent",
                    },
                )
        try:
            if returning:
                result = await execute_reattempt_over_return(
                    session, tms_client, shipment, conv.id, endpoint, payload
                )
            else:
                result = await execute_idempotent_write(
                    session,
                    tms_client,
                    shipment,
                    conv.id,
                    action,
                    endpoint,
                    payload,
                )
        except TmsRetryRefused as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY
                if exc.tms_unreadable
                else status.HTTP_409_CONFLICT,
                detail=exc.detail,
            ) from exc
        except TmsWriteUnknownOutcomeError as exc:
            conv = (
                await session.execute(
                    select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
                )
            ).scalar_one_or_none()
            if conv is not None:
                conv.pending_action = {
                    "action": "ops_reconcile",
                    "original_action": action,
                    "idempotency_key": exc.idempotency_key,
                    "status": "unknown_timeout",
                }
                session.add(
                    TimelineEvent(
                        shipment_id=shipment.id,
                        tms_key_hash=shipment.tms_key_hash,
                        awb=shipment.awb,
                        conversation_id=conv.id,
                        actor=TimelineActor.OPS.value,
                        event_type="ops_write_unknown",
                        payload_masked={
                            "action": action,
                            "idempotency_key": exc.idempotency_key,
                        },
                    )
                )
                await session.commit()
            await _broadcast(
                request,
                {
                    "event": "conversation_updated",
                    "action": "ops_write_unknown",
                    "conversation_id": str(conv_uuid),
                    "awb": shipment.awb,
                    "state": ConversationState.HUMAN_TAKEOVER.value,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="TMS write outcome unknown; use Check TMS & retry to reconcile",
            ) from exc
        except TmsWritePermanentError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY
                if exc.status_code and 400 <= exc.status_code < 500
                else status.HTTP_502_BAD_GATEWAY,
                detail=scrub_pii(exc.safe_detail) or "TMS rejected the write request",
            ) from exc

    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    target_state = (
        ConversationState.RTO_CONFIRMED.value
        if action == "rto"
        else ConversationState.RESOLVED.value
    )
    conv.final_action = action
    conv.resolved_at = conv.resolved_at or now
    conv.pending_action = None
    conv.taken_over_by = None
    conv.next_reminder_at = None
    conv.next_voice_at = None
    if not conv.opted_out:
        conv.state = target_state

    if result.status:
        ship_row = await session.get(Shipment, conv.shipment_id)
        if ship_row is not None:
            ship_row.tms_status = scrub_pii(result.status)[:64]

    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.OPS.value,
            event_type="outcome_confirmed",
            payload_masked={
                "channel": "ops",
                "action": action,
                "pending": _mask_pending_action(payload),
                "idempotency_key": result.idempotency_key,
                "deduped": bool(result.deduped),
            },
        )
    )
    await session.commit()

    await _broadcast(
        request,
        {
            "event": "conversation_updated",
            "action": "ops_writeback",
            "conversation_id": str(conv.id),
            "awb": conv.awb,
            "state": conv.state,
            "final_action": conv.final_action,
            "opted_out": conv.opted_out,
        },
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "state": conv.state,
        "final_action": conv.final_action,
        "idempotency_key": result.idempotency_key,
        "deduped": bool(result.deduped),
    }


@router.post("/conversations/{conversation_id}/retry-write")
async def ops_retry_unknown_write(
    conversation_id: str,
    request: Request,
    body: OpsRetryWriteRequest = Body(default_factory=OpsRetryWriteRequest),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Re-check TMS first and retry an unknown write with the exact same idempotency key (task 5.2)."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = await session.get(Conversation, conv_uuid)
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    shipment = await session.get(Shipment, conv.shipment_id)
    if shipment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found",
        )

    target_key = (body.idempotency_key or "").strip()
    if not target_key and isinstance(conv.pending_action, dict):
        if conv.pending_action.get("action") == "ops_reconcile":
            target_key = str(conv.pending_action.get("idempotency_key") or "").strip()

    ledger_query = select(IdempotencyLedger).where(
        IdempotencyLedger.tms_key_hash == shipment.tms_key_hash,
        IdempotencyLedger.awb == shipment.awb,
    )
    if target_key:
        ledger_query = ledger_query.where(IdempotencyLedger.idempotency_key == target_key)
    else:
        ledger_query = ledger_query.where(
            IdempotencyLedger.status.in_(
                (
                    IdempotencyStatus.UNKNOWN_TIMEOUT.value,
                    IdempotencyStatus.PENDING.value,
                )
            )
        ).order_by(IdempotencyLedger.updated_at.desc()).limit(1)

    ledger = (await session.execute(ledger_query)).scalar_one_or_none()
    if ledger is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No unknown TMS write found for this conversation",
        )

    action = ledger.action
    # A STOP can always be retried. Anything else needs the desk to hold the chat.
    if action != "opt_out" and conv.state not in (
        ConversationState.HUMAN_TAKEOVER.value,
        ConversationState.OPTED_OUT.value,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Take over the conversation before retrying this write",
        )
    idempotency_key = ledger.idempotency_key
    stored_payload = dict(ledger.request_payload or {})
    endpoint = _endpoint_for_action(shipment.awb, action)

    # Reconstruct non-redacted retry payload safely; never send "[REDACTED]" to TMS.
    retry_payload = dict(stored_payload)
    if action == "reattempt":
        if retry_payload.get("note") == "[REDACTED]":
            retry_payload["note"] = (body.note or "").strip()
        elif body.note is not None:
            retry_payload["note"] = body.note.strip()
    elif action == "address_update":
        raw_line1 = (body.line1 or "").strip()
        if retry_payload.get("line1") == "[REDACTED]" or not str(retry_payload.get("line1") or "").strip():
            if not raw_line1:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Street address (line1) is required to verify or retry an address update",
                )
            retry_payload["line1"] = raw_line1
        if retry_payload.get("landmark") == "[REDACTED]":
            retry_payload["landmark"] = (body.landmark or "").strip()
        if body.city:
            retry_payload["city"] = body.city.strip()

    tenant_api_key = _resolve_tenant_tms_key(request, shipment)
    await session.commit()

    async with open_tms_client(request, tenant_api_key) as tms_client:
        try:
            result, reconciled, retried = await retry_or_reconcile_write(
                session,
                tms_client,
                shipment,
                conv.id,
                idempotency_key,
                endpoint,
                retry_payload,
            )
        except TmsRetryRefused as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY
                if exc.tms_unreadable
                else status.HTTP_409_CONFLICT,
                detail=exc.detail,
            ) from exc
        except TmsWriteUnknownOutcomeError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="TMS write still has unknown outcome; please retry again shortly",
            ) from exc
        except TmsWritePermanentError as exc:
            # The outcome is known now, so the desk is told to book again, not to retry.
            conv = (
                await session.execute(
                    select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
                )
            ).scalar_one()
            if (conv.pending_action or {}).get("idempotency_key") == idempotency_key:
                conv.pending_action = {**conv.pending_action, "status": "failed_permanent"}
            await session.commit()
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY
                if exc.status_code and 400 <= exc.status_code < 500
                else status.HTTP_502_BAD_GATEWAY,
                detail=scrub_pii(exc.safe_detail) or "TMS permanently rejected the write",
            ) from exc

    now = datetime.now(UTC)
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")

    if (
        isinstance(conv.pending_action, dict)
        and conv.pending_action.get("action") == "ops_reconcile"
        and conv.pending_action.get("idempotency_key") == idempotency_key
    ):
        conv.pending_action = None

    if action in _VALID_ACTIONS:
        conv.final_action = action
        conv.resolved_at = conv.resolved_at or now
        conv.taken_over_by = None
        conv.next_reminder_at = None
        conv.next_voice_at = None
        if not conv.opted_out and conv.state != ConversationState.OPTED_OUT.value:
            conv.state = (
                ConversationState.RTO_CONFIRMED.value
                if action == "rto"
                else ConversationState.RESOLVED.value
            )

    if result.status:
        ship_row = await session.get(Shipment, conv.shipment_id)
        if ship_row is not None:
            ship_row.tms_status = scrub_pii(result.status)[:64]

    session.add(
        TimelineEvent(
            shipment_id=conv.shipment_id,
            tms_key_hash=conv.tms_key_hash,
            awb=conv.awb,
            conversation_id=conv.id,
            actor=TimelineActor.OPS.value,
            event_type="outcome_confirmed" if action in _VALID_ACTIONS else "ops_write_reconciled",
            payload_masked={
                "channel": "ops",
                "action": action,
                "idempotency_key": idempotency_key,
                "reconciled": reconciled,
                "retried": retried,
            },
        )
    )
    await session.commit()

    await _broadcast(
        request,
        {
            "event": "conversation_updated",
            "action": "ops_retry_write",
            "conversation_id": str(conv.id),
            "awb": conv.awb,
            "state": conv.state,
            "final_action": conv.final_action,
            "opted_out": conv.opted_out,
        },
    )
    return {
        "ok": True,
        "conversation_id": str(conv.id),
        "state": conv.state,
        "final_action": conv.final_action,
        "idempotency_key": idempotency_key,
        "reconciled": reconciled,
        "retried": retried,
    }


_NON_ESCALATABLE_STATES = frozenset(
    {
        ConversationState.HUMAN_TAKEOVER.value,
        ConversationState.OPTED_OUT.value,
        ConversationState.CLOSED_POLITE.value,
        ConversationState.RESOLVED.value,
        ConversationState.RTO_CONFIRMED.value,
    }
)


@router.post("/conversations/{conversation_id}/voice-escalate")
async def voice_escalate_conversation(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Manually escalate a conversation to the voice bridge."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = (
        await session.execute(
            select(Conversation).where(Conversation.id == conv_uuid).with_for_update()
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    shipment = await session.get(Shipment, conv.shipment_id)
    is_opted_out = (
        conv.opted_out
        or conv.state == ConversationState.OPTED_OUT.value
        or (
            shipment is not None
            and await _is_phone_opted_out(
                session, conv.tms_key_hash, shipment.customer_phone_hash
            )
        )
    )
    if is_opted_out:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot escalate an opted-out conversation to voice",
        )

    if conv.state in _NON_ESCALATABLE_STATES:
        state_val = conv.state
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot escalate conversation in state {state_val} to voice",
        )

    previous_state = conv.state
    orchestrator = get_orchestrator(request)
    await orchestrator.escalate_to_voice(session, conv_uuid)
    await session.refresh(conv)

    if (
        previous_state != ConversationState.VOICE_ESCALATED.value
        and conv.state == ConversationState.VOICE_ESCALATED.value
    ):
        await _broadcast(
            request,
            {
                "event": "conversation_updated",
                "action": "voice_escalate",
                "conversation_id": str(conv.id),
                "awb": conv.awb,
                "state": conv.state,
            },
        )
    if conv.state != ConversationState.VOICE_ESCALATED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Not escalated: this chat already has a confirmed outcome",
        )
    return {"ok": True, "conversation_id": str(conv.id), "state": conv.state}


@router.get("/shipments/{awb}/timeline")
async def get_shipment_timeline(
    awb: str,
    tms_key_hash: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return append-only masked audit timeline events for an AWB scoped to one tenant."""
    if tms_key_hash and tms_key_hash.strip():
        scoped_hash = tms_key_hash.strip()
    else:
        tenant_hashes_stmt = union(
            select(Shipment.tms_key_hash).where(Shipment.awb == awb),
            select(TimelineEvent.tms_key_hash).where(TimelineEvent.awb == awb),
        )
        tenant_hashes = list((await session.execute(tenant_hashes_stmt)).scalars().all())
        if len(tenant_hashes) > 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    "Multiple tenants share this AWB; pass ?tms_key_hash=... "
                    "to select a single tenant timeline"
                ),
            )
        if not tenant_hashes:
            return {"awb": awb, "events": []}
        scoped_hash = tenant_hashes[0]

    events = (
        await session.execute(
            select(TimelineEvent)
            .where(TimelineEvent.awb == awb, TimelineEvent.tms_key_hash == scoped_hash)
            .order_by(TimelineEvent.created_at.asc(), TimelineEvent.id.asc())
        )
    ).scalars().all()
    return {"awb": awb, "events": [_serialize_timeline_event(e) for e in events]}


@router.get("/brands")
async def list_brands(session: AsyncSession = Depends(get_db)) -> list[dict[str, Any]]:
    """List all configured brands."""
    brands = (
        await session.execute(select(BrandConfig).order_by(BrandConfig.brand_name.asc()))
    ).scalars().all()
    return [_serialize_brand(brand) for brand in brands]


@router.get("/brands/{brand_name}")
async def get_brand(
    brand_name: str,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return a single brand's G2 configuration."""
    brand = (
        await session.execute(
            select(BrandConfig).where(BrandConfig.brand_name == brand_name)
        )
    ).scalar_one_or_none()
    if brand is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Brand not found",
        )
    return _serialize_brand(brand)


@router.put("/brands/{brand_name}")
async def update_brand(
    brand_name: str,
    body: BrandConfigUpdate,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create or update a brand's tone, allowed actions, languages, and escalation."""
    cleaned_name = brand_name.strip()
    if not cleaned_name:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="brand_name must not be empty",
        )

    brand = (
        await session.execute(
            select(BrandConfig).where(BrandConfig.brand_name == cleaned_name)
        )
    ).scalar_one_or_none()
    if brand is None:
        brand = BrandConfig(
            brand_name=cleaned_name,
            tone=body.tone or "warm_concise",
            allowed_actions=list(body.allowed_actions or sorted(_VALID_ACTIONS)),
            languages=list(body.languages or sorted(_VALID_LANGUAGES)),
            escalation_contact=body.escalation_contact,
        )
        session.add(brand)
    else:
        if body.tone is not None:
            brand.tone = body.tone
        if body.allowed_actions is not None:
            brand.allowed_actions = body.allowed_actions
        if body.languages is not None:
            brand.languages = body.languages
        if "escalation_contact" in body.model_fields_set:
            brand.escalation_contact = body.escalation_contact

    await session.commit()
    await session.refresh(brand)
    return _serialize_brand(brand)


@router.get("/metrics")
async def get_metrics(
    request: Request,
    include_eval: bool = Query(default=False),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Compute live KPIs directly from Postgres including SQL PERCENTILE_CONT(0.5)."""
    settings = get_app_settings(request)
    base_filter = [] if include_eval else [Conversation.is_eval.is_(False)]

    is_rescued = Conversation.final_action.in_(_RESCUE_ACTIONS)
    is_resolved = Conversation.state.in_(_TERMINAL_STATES) | Conversation.resolved_at.is_not(None)
    is_rto = (Conversation.final_action == "rto") | (
        Conversation.state == ConversationState.RTO_CONFIRMED.value
    )
    is_opt_out = Conversation.opted_out.is_(True) | (
        Conversation.state == ConversationState.OPTED_OUT.value
    )

    median_expr = (
        func.percentile_cont(0.5)
        .within_group(func.extract("epoch", Conversation.resolved_at - Conversation.created_at))
        .filter(Conversation.resolved_at.is_not(None))
    )

    agg_stmt = select(
        func.count(Conversation.id).label("contacted"),
        func.count(Conversation.id).filter(is_resolved).label("resolved"),
        func.count(Conversation.id).filter(is_rescued).label("rescued_count"),
        func.count(Conversation.id).filter(is_rto).label("rto_confirmed"),
        func.count(Conversation.id).filter(is_opt_out).label("opted_out"),
        median_expr.label("median_seconds"),
        func.coalesce(func.sum(Conversation.estimated_cost_inr), 0).label("total_cost_inr"),
    ).where(*base_filter)

    row = (await session.execute(agg_stmt)).one()
    contacted = int(row.contacted or 0)
    resolved = int(row.resolved or 0)
    rescued_count = int(row.rescued_count or 0)
    rto_confirmed = int(row.rto_confirmed or 0)
    opted_out = int(row.opted_out or 0)
    total_cost = float(row.total_cost_inr or 0.0)
    median_seconds = float(row.median_seconds) if row.median_seconds is not None else 0.0

    lang_rows = (
        await session.execute(
            select(
                Conversation.language,
                func.count(Conversation.id).label("total"),
                func.count(Conversation.id).filter(is_rescued).label("rescued"),
            )
            .where(*base_filter)
            .group_by(Conversation.language)
            .order_by(Conversation.language.asc())
        )
    ).all()

    reason_rows = (
        await session.execute(
            select(
                Shipment.reason_code,
                func.count(Conversation.id).label("total"),
                func.count(Conversation.id).filter(is_rescued).label("rescued"),
            )
            .join(Shipment, Conversation.shipment_id == Shipment.id)
            .where(*base_filter)
            .group_by(Shipment.reason_code)
            .order_by(Shipment.reason_code.asc())
        )
    ).all()

    return {
        "include_eval": include_eval,
        "contacted": contacted,
        "resolved": resolved,
        "rescued_count": rescued_count,
        "rescued_pct": round((rescued_count / contacted) * 100.0, 2) if contacted > 0 else 0.0,
        "rto_confirmed": rto_confirmed,
        "opted_out": opted_out,
        "median_time_to_resolve_seconds": round(median_seconds, 2),
        # Without token rates every cost reads as zero, which must not look like a result.
        "rates_configured": bool(
            settings.LLM_INPUT_INR_PER_1M > 0 and settings.LLM_OUTPUT_INR_PER_1M > 0
        ),
        "total_cost_inr": round(total_cost, 4),
        "avg_cost_inr_per_rescue": (
            round(total_cost / rescued_count, 4) if rescued_count > 0 else 0.0
        ),
        "by_language": [
            {"language": r.language, "total": int(r.total), "rescued": int(r.rescued)}
            for r in lang_rows
        ],
        "by_reason_code": [
            {"reason_code": r.reason_code, "total": int(r.total), "rescued": int(r.rescued)}
            for r in reason_rows
        ],
    }


@router.get("/eval-report")
async def get_eval_report() -> dict[str, Any]:
    """Return the latest G1 evaluation report JSON if present on disk."""
    report_path = _resolve_eval_report_path()
    if not report_path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Eval report not found",
        )
    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("eval_report_read_failed error_type=%s", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to read eval report",
        ) from exc
    if not isinstance(payload, dict):
        return {"report": payload}
    return payload
