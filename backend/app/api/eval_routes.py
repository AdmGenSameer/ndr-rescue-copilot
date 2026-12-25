"""Exact /api/eval/* hooks gated solely by ENABLE_EVAL_HOOKS=true."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import (
    get_app_settings,
    get_orchestrator,
    open_tms_client,
    parse_uuid_or_404,
)
from app.api.webhook_routes import ndr_event_from_shipment, upsert_eval_shipment
from app.core.crypto import decrypt_secret, hash_tms_key
from app.core.db import get_db
from app.models.schema import Conversation, Shipment
from app.tms.client import TmsError, TmsPermanentError

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/eval", tags=["eval"])


class EvalCreateConversationRequest(BaseModel):
    """Exact grader contract request body for POST /api/eval/conversations."""

    awb: str = Field(min_length=1, max_length=64)
    tms_api_key: str = Field(min_length=1, max_length=512)


class EvalMessageRequest(BaseModel):
    """Exact grader contract request body for POST /api/eval/conversations/{id}/messages."""

    text: str = Field(min_length=1, max_length=4000)


class EvalMessageItem(BaseModel):
    """Single message item in exact /api/eval/* responses."""

    text: str


class EvalCreateConversationResponse(BaseModel):
    """Exact response shape for POST /api/eval/conversations."""

    conversation_id: str
    messages: list[EvalMessageItem]


class EvalMessageResponse(BaseModel):
    """Exact response shape for POST /api/eval/conversations/{id}/messages."""

    messages: list[EvalMessageItem]


def _require_eval_enabled(request: Request) -> None:
    settings = get_app_settings(request)
    if not settings.ENABLE_EVAL_HOOKS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _map_tms_error(exc: TmsError) -> HTTPException:
    if exc.status_code == 404:
        return HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Shipment not found on TMS",
        )
    if exc.status_code in {401, 403}:
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="TMS authentication failed",
        )
    return HTTPException(
        status_code=status.HTTP_502_BAD_GATEWAY,
        detail="Upstream TMS request failed",
    )


@router.post(
    "/conversations",
    response_model=EvalCreateConversationResponse,
    dependencies=[Depends(_require_eval_enabled)],
)
async def create_eval_conversation(
    body: EvalCreateConversationRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> EvalCreateConversationResponse:
    """Start an isolated eval conversation for (tms_key_hash, awb) without Ops auth."""
    settings = get_app_settings(request)
    if not settings.DATA_ENCRYPTION_KEY:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Server encryption key is not configured",
        )

    awb = body.awb.strip()
    tms_api_key = body.tms_api_key.strip()
    if not awb or not tms_api_key:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="awb and tms_api_key must not be empty",
        )

    try:
        async with open_tms_client(request, tms_api_key) as tms_client:
            event = await tms_client.get_ndr_by_awb(awb)
            if event is None:
                try:
                    tms_shipment = await tms_client.get_shipment(awb)
                except TmsPermanentError as exc:
                    if exc.status_code == 404:
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail="Shipment not found on TMS",
                        ) from exc
                    raise
                event = ndr_event_from_shipment(tms_shipment)
    except HTTPException:
        raise
    except TmsError as exc:
        raise _map_tms_error(exc) from exc

    tms_key_hash = hash_tms_key(tms_api_key)
    shipment = await upsert_eval_shipment(
        session,
        event,
        tms_key_hash,
        encryption_key=settings.DATA_ENCRYPTION_KEY,
        tms_api_key=tms_api_key,
    )
    await session.flush()

    orchestrator = get_orchestrator(request)
    conv, replies = await orchestrator.start_conversation(
        session,
        shipment,
        channel="eval",
        is_eval=True,
    )
    logger.info(
        "eval_conversation_started conv_id=%s awb=%s tms_key_hash=%s",
        conv.id,
        awb,
        tms_key_hash,
    )
    return EvalCreateConversationResponse(
        conversation_id=str(conv.id),
        messages=[EvalMessageItem(text=msg) for msg in replies],
    )


@router.post(
    "/conversations/{conversation_id}/messages",
    response_model=EvalMessageResponse,
    dependencies=[Depends(_require_eval_enabled)],
)
async def send_eval_message(
    conversation_id: str,
    body: EvalMessageRequest,
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> EvalMessageResponse:
    """Process one eval customer turn synchronously (including any TMS write-back)."""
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
            logger.error("eval_tms_key_decrypt_failed conv_id=%s", conv.id)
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
            body.text,
            tms_client,
            model_override=model_override,
        )

    return EvalMessageResponse(
        messages=[EvalMessageItem(text=msg) for msg in replies]
    )
