"""Webhooks that WhatsApp and Telegram call with customer messages."""

import hashlib
import hmac
import json
import secrets
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import PlainTextResponse

from app.api.auth import get_app_settings
from app.messaging.inbound import (
    apply_statuses,
    parse_telegram,
    parse_whatsapp,
    receive_message,
    spawn,
)
from app.messaging.providers import telegram_enabled, telegram_webhook_secret, whatsapp_enabled

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _refused() -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid signature")


def _same(given: str, expected: str) -> bool:
    return secrets.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def _parse(body: bytes) -> dict[str, Any]:
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid JSON payload"
        ) from exc
    return payload if isinstance(payload, dict) else {}


@router.get("/whatsapp")
async def verify_whatsapp_webhook(request: Request) -> PlainTextResponse:
    """Answer Meta's check when the webhook address is saved in the app dashboard."""
    settings = get_app_settings(request)
    if not whatsapp_enabled(settings):
        raise _not_found()
    params = request.query_params
    if params.get("hub.mode") != "subscribe" or not _same(
        params.get("hub.verify_token", ""), settings.WHATSAPP_VERIFY_TOKEN.strip()
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid verify token")
    return PlainTextResponse(params.get("hub.challenge", ""))


@router.post("/whatsapp")
async def receive_whatsapp_webhook(request: Request) -> dict[str, bool]:
    """Store WhatsApp messages and delivery reports, signed with the app secret."""
    settings = get_app_settings(request)
    if not whatsapp_enabled(settings):
        raise _not_found()
    body = await request.body()
    digest = hmac.new(
        settings.WHATSAPP_APP_SECRET.strip().encode("utf-8"), body, hashlib.sha256
    ).hexdigest()
    if not _same(request.headers.get("x-hub-signature-256", ""), f"sha256={digest}"):
        raise _refused()
    messages, statuses = parse_whatsapp(_parse(body), settings.WHATSAPP_PHONE_NUMBER_ID.strip())
    for message in messages:
        await receive_message(request.app, settings, message)
    if statuses:
        spawn(request.app, apply_statuses(request.app, statuses))
    return {"ok": True}


@router.post("/telegram")
async def receive_telegram_webhook(request: Request) -> dict[str, bool]:
    """Store Telegram messages, authenticated by the secret we registered."""
    settings = get_app_settings(request)
    if not telegram_enabled(settings):
        raise _not_found()
    if not _same(
        request.headers.get("x-telegram-bot-api-secret-token", ""),
        telegram_webhook_secret(settings),
    ):
        raise _refused()
    message = parse_telegram(_parse(await request.body()))
    if message is not None:
        await receive_message(request.app, settings, message)
    return {"ok": True}
