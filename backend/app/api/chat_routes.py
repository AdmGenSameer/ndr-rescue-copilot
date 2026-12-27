"""UUID-scoped customer chat endpoints (no Ops token required)."""

import logging
import secrets
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    get_app_settings,
    get_orchestrator,
    get_ws_manager,
    open_tms_client,
    parse_uuid_or_404,
    require_ops_auth,
    set_call_pass,
)
from app.api.webhook_routes import ingest_shipment_from_ndr
from app.core.config import Settings
from app.core.crypto import decrypt_secret, hash_phone, hash_tms_key
from app.core.db import get_db
from app.models.schema import Conversation, ConversationState, Message, OptOut, Shipment
from app.tms.client import TmsError
from app.tms.schemas import TmsNdrEvent

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/chat", tags=["chat"])


class ChatMessageRequest(BaseModel):
    """Customer message payload for POST /api/chat/{conversation_id}/messages."""

    text: str = Field(min_length=1, max_length=4000)


class SpawnSandboxRequest(BaseModel):
    """Optional parameters for demo sandbox NDR creation."""

    brand_name: str | None = Field(default=None, max_length=160)
    reason_code: str | None = Field(default=None, max_length=64)
    language: str | None = Field(default=None, max_length=16)
    customer_name: str | None = Field(default=None, max_length=120)
    city: str | None = Field(default=None, max_length=100)
    pincode: str | None = Field(default=None, max_length=12)
    cod_amount: str | None = Field(default=None, max_length=32)


@router.post("/spawn", dependencies=[Depends(require_ops_auth)])
async def spawn_demo_conversation(
    request: Request,
    body: SpawnSandboxRequest = Body(default_factory=SpawnSandboxRequest),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Create a fresh sandbox NDR on the configured TMS key and open a web chat."""
    settings = get_app_settings(request)
    tms_api_key = settings.TMS_API_KEY.strip()
    if not tms_api_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Demo spawning is unavailable: TMS_API_KEY is not configured",
        )

    try:
        async with open_tms_client(request, tms_api_key) as tms_client:
            data = await tms_client.create_sandbox_ndr(
                reason_code=body.reason_code or "CUSTOMER_NOT_REACHABLE",
                language=body.language or "en",
                customer_name=body.customer_name or "Demo Customer",
                brand_name=body.brand_name,
                city=body.city,
                pincode=body.pincode,
                cod_amount=body.cod_amount,
            )
    except TmsError as exc:
        logger.warning("chat_spawn_tms_error status_code=%s", exc.status_code)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Unable to create sandbox NDR on TMS",
        ) from exc

    try:
        event = TmsNdrEvent.model_validate(data)
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Invalid NDR response from TMS sandbox",
        ) from exc

    # Isolate each interactive demo chat with a unique synthetic phone so
    # testing STOP in one demo never pre-blocks subsequent spawned demos.
    event.customer_phone = f"9{secrets.randbelow(900_000_000) + 100_000_000}"

    tms_key_hash = hash_tms_key(tms_api_key)
    shipment, created = await ingest_shipment_from_ndr(
        session,
        event,
        tms_key_hash,
        source="poll",
        encryption_key=settings.DATA_ENCRYPTION_KEY,
        tms_api_key=tms_api_key,
    )
    conv: Conversation | None = None
    replies: list[str] = []
    if not created:
        # The webhook or the poll stored this NDR first, with the shared sandbox phone.
        shipment.customer_phone_hash = hash_phone(event.customer_phone)
        conv = (
            await session.execute(
                select(Conversation)
                .where(
                    Conversation.shipment_id == shipment.id,
                    Conversation.is_eval.is_(False),
                    Conversation.opted_out.is_(False),
                )
                .order_by(Conversation.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if conv is not None:
            replies = list(
                (
                    await session.execute(
                        select(Message.body_raw)
                        .where(
                            Message.conversation_id == conv.id,
                            Message.direction == "outbound",
                        )
                        .order_by(Message.created_at)
                    )
                ).scalars()
            )
            await session.commit()
    if conv is None:
        await session.flush()
        conv, replies = await get_orchestrator(request).start_conversation(
            session,
            shipment,
            channel="whatsapp_web",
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

    return {
        "conversation_id": str(conv.id),
        "awb": shipment.awb,
        "brand_name": shipment.brand_name,
        "reason_code": shipment.reason_code,
        "state": conv.state,
        "language": conv.language,
        "messages": [{"text": msg} for msg in replies],
    }


async def _call_is_waiting(
    session: AsyncSession, conv: Conversation, shipment: Shipment, settings: Settings
) -> bool:
    """True if the customer page should ring: we escalated to voice and may still call them."""
    if (
        conv.state != ConversationState.VOICE_ESCALATED.value
        or conv.opted_out
        or not settings.GEMINI_API_KEY.strip()
        or not settings.VOICE_LIVE_MODEL.strip()
    ):
        return False
    if not shipment.customer_phone_hash:
        return True
    blocked = await session.get(OptOut, (shipment.tms_key_hash, shipment.customer_phone_hash))
    return blocked is None


@router.post("/{conversation_id}/call-pass")
async def issue_call_pass(
    conversation_id: str,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """Let the customer answer a waiting call, without any ops credential."""
    conv_uuid = parse_uuid_or_404(conversation_id, "Conversation")
    conv = await session.get(Conversation, conv_uuid)
    shipment = await session.get(Shipment, conv.shipment_id) if conv is not None else None
    if conv is None or shipment is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )
    settings = get_app_settings(request)
    if not await _call_is_waiting(session, conv, shipment, settings):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="No call is waiting",
        )
    set_call_pass(request, response, conv.id, settings)
    return {"ok": True}


@router.get("/{conversation_id}")
async def get_chat_conversation(
    conversation_id: str,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Return safe customer-facing chat history and state for one UUID."""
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
            detail="Conversation not found",
        )

    msgs = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conv.id)
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
    ).scalars().all()

    return {
        "conversation_id": str(conv.id),
        "awb": shipment.awb,
        "brand_name": shipment.brand_name,
        "reason_code": shipment.reason_code,
        "state": conv.state,
        "language": conv.language,
        "opted_out": conv.opted_out,
        "call_waiting": await _call_is_waiting(
            session, conv, shipment, get_app_settings(request)
        ),
        "messages": [
            {
                "direction": m.direction,
                "channel": m.channel,
                "text": m.body_raw,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ],
    }


@router.post("/{conversation_id}/messages")
async def post_chat_message(
    conversation_id: str,
    body: ChatMessageRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Process a customer chat message synchronously and broadcast Ops updates."""
    text = body.text.strip()
    if not text:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Message text must not be empty",
        )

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
            detail="Conversation not found",
        )

    settings = get_app_settings(request)
    tenant_api_key = ""
    if shipment.tms_key_ref:
        if not settings.DATA_ENCRYPTION_KEY:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Server encryption key is not configured",
            )
        try:
            tenant_api_key = decrypt_secret(shipment.tms_key_ref, settings.DATA_ENCRYPTION_KEY)
        except Exception as exc:
            logger.error("chat_tms_key_decrypt_failed conv_id=%s", conv.id)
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

    orchestrator = get_orchestrator(request)
    model_override = getattr(request.app.state, "llm_model_override", None)
    async with open_tms_client(request, tenant_api_key) as tms_client:
        replies = await orchestrator.handle_customer_message(
            session,
            conv_uuid,
            text,
            tms_client,
            model_override=model_override,
        )

    await session.refresh(conv)
    ws_manager = get_ws_manager(request)
    if ws_manager is not None:
        await ws_manager.broadcast(
            {
                "event": "conversation_updated",
                "conversation_id": str(conv.id),
                "awb": conv.awb,
                "state": conv.state,
                "language": conv.language,
                "final_action": conv.final_action,
                "opted_out": conv.opted_out,
            }
        )

    return {
        "messages": [{"text": msg} for msg in replies],
        "state": conv.state,
        "language": conv.language,
        "opted_out": conv.opted_out,
    }
