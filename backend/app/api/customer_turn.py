"""One customer message in, the agent's replies out: shared by the web chat and the messengers."""

import logging

from fastapi import FastAPI, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import open_tms_client_for_app
from app.core.crypto import decrypt_secret
from app.models.schema import Conversation, Shipment

logger = logging.getLogger(__name__)


async def broadcast_conversation(app: FastAPI, conv: Conversation) -> None:
    """Tell open consoles that a conversation changed."""
    ws_manager = getattr(app.state, "ws_manager", None)
    if ws_manager is None:
        return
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


async def run_customer_turn(
    app: FastAPI,
    session: AsyncSession,
    conv: Conversation,
    shipment: Shipment,
    text: str,
) -> list[str]:
    """Run one turn with the shipment's own TMS key, then update open consoles."""
    settings = app.state.settings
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

    async with open_tms_client_for_app(app, tenant_api_key) as tms_client:
        replies = await app.state.orchestrator.handle_customer_message(
            session,
            conv.id,
            text,
            tms_client,
            model_override=getattr(app.state, "llm_model_override", None),
        )

    await session.refresh(conv)
    await broadcast_conversation(app, conv)
    return replies
