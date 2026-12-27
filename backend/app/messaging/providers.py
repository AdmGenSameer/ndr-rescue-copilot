"""Settings checks and HTTP calls for WhatsApp and Telegram."""

from dataclasses import dataclass
import hashlib
import hmac
import json
from typing import Any
from uuid import UUID

import httpx

from app.agent.templates import render_template
from app.core.config import Settings
from app.core.crypto import decrypt_secret, hash_phone, normalize_phone_digits
from app.models.schema import Language, Shipment

WHATSAPP = "whatsapp"
TELEGRAM = "telegram"

_SEND_TIMEOUT_SECONDS = 10.0
# Meta's "try again later" codes: throughput, rate and temporary service limits.
_WHATSAPP_RETRY_CODES = {4, 80007, 130429, 131000, 131016, 131056}


@dataclass(frozen=True)
class SendResult:
    """Outcome of one send: ``sent``, ``retry``, ``failed`` or ``unknown``."""

    status: str
    external_id: str | None = None
    error_code: str | None = None
    retry_after: float | None = None


def telegram_enabled(settings: Settings) -> bool:
    """True when every setting Telegram needs is present."""
    return bool(
        settings.TELEGRAM_BOT_TOKEN.strip()
        and settings.TELEGRAM_BOT_USERNAME.strip()
        and settings.PUBLIC_BASE_URL.strip().startswith("https://")
        and settings.DATA_ENCRYPTION_KEY
    )


def whatsapp_enabled(settings: Settings) -> bool:
    """True when every setting WhatsApp needs is present."""
    return bool(
        settings.WHATSAPP_PHONE_NUMBER_ID.strip()
        and settings.WHATSAPP_ACCESS_TOKEN.strip()
        and settings.WHATSAPP_APP_SECRET.strip()
        and settings.WHATSAPP_VERIFY_TOKEN.strip()
        and settings.DATA_ENCRYPTION_KEY
    )


def enabled_providers(settings: Settings) -> list[str]:
    """Channels that may send and receive with the current settings."""
    return [
        name
        for name, enabled in (
            (WHATSAPP, whatsapp_enabled(settings)),
            (TELEGRAM, telegram_enabled(settings)),
        )
        if enabled
    ]


def telegram_webhook_secret(settings: Settings) -> str:
    """Value Telegram repeats in a header, derived so there is one secret less to configure."""
    return hmac.new(
        settings.TELEGRAM_BOT_TOKEN.strip().encode("utf-8"),
        b"dellivery-telegram-webhook-v1",
        hashlib.sha256,
    ).hexdigest()


def address_hash(provider: str, address: str) -> str:
    """Lookup hash of a phone number or chat id. WhatsApp's equals the opt-out phone hash."""
    if provider == WHATSAPP:
        return hash_phone(address)
    return hashlib.sha256(f"{provider}:{address}".encode("utf-8")).hexdigest()


def continue_links(settings: Settings, conversation_id: UUID) -> dict[str, str]:
    """Links that move one web chat to the customer's own messaging app.

    The code is the conversation id, which already is the secret in the web chat's URL.
    """
    links: dict[str, str] = {}
    number = "".join(ch for ch in settings.WHATSAPP_DISPLAY_NUMBER if ch.isdigit())
    if whatsapp_enabled(settings) and number:
        links[WHATSAPP] = f"https://wa.me/{number}?text=START%20{conversation_id.hex}"
    if telegram_enabled(settings):
        username = settings.TELEGRAM_BOT_USERNAME.strip().lstrip("@")
        links[TELEGRAM] = f"https://t.me/{username}?start={conversation_id.hex}"
    return links


def recipient_allowed(settings: Settings, phone: str) -> bool:
    """True if ``WHATSAPP_RECIPIENTS`` lets us message this number first."""
    allowed = settings.WHATSAPP_RECIPIENTS.strip()
    if allowed == "*":
        return True
    digits = normalize_phone_digits(phone)
    return bool(digits) and digits in {
        normalize_phone_digits(item) for item in allowed.split(",") if item.strip()
    }


def outreach_phone(settings: Settings, shipment: Shipment) -> str | None:
    """Number in WhatsApp's format if we may message this customer first, else None."""
    if not whatsapp_enabled(settings) or not shipment.customer_pii_enc:
        return None
    try:
        pii = json.loads(decrypt_secret(shipment.customer_pii_enc, settings.DATA_ENCRYPTION_KEY))
        phone = str(pii.get("customer_phone") or "")
    except Exception:
        return None
    # Without the matching hash a STOP could not be enforced for this number.
    if not phone or shipment.customer_phone_hash != hash_phone(phone):
        return None
    digits = normalize_phone_digits(phone)
    if len(digits) != 10 or digits[0] not in "6789" or not recipient_allowed(settings, phone):
        return None
    return f"91{digits}"


def ingest_channel(settings: Settings, shipment: Shipment) -> str:
    """Channel for a new real NDR: WhatsApp when we may message the customer, else the web."""
    return WHATSAPP if outreach_phone(settings, shipment) else "whatsapp_web"


def whatsapp_template(
    settings: Settings, key: str, language: Language, brand_name: str, awb: str
) -> dict[str, Any]:
    """Build the approved-template payload that stands in for one of our own templates."""
    # WhatsApp has no language code for Hinglish, so it gets its own name under English.
    hinglish = language == Language.HINGLISH
    return {
        "name": f"{settings.WHATSAPP_TEMPLATE_PREFIX}_{key}{'_hinglish' if hinglish else ''}",
        "language": {"code": "en" if hinglish else language.value},
        "components": [
            {
                "type": "body",
                "parameters": [
                    {"type": "text", "text": " ".join(brand_name.split()) or "order"},
                    {"type": "text", "text": awb},
                ],
            }
        ],
    }


def whatsapp_template_body(key: str, language: Language) -> str:
    """Text to submit to Meta for approval, with its numbered placeholders."""
    return render_template(key, language, brand_name="{{1}}", awb="{{2}}")


async def _post(url: str, payload: dict[str, Any], headers: dict[str, str]) -> Any:
    """POST once. Returns the response, or a SendResult if there was none."""
    try:
        async with httpx.AsyncClient(timeout=_SEND_TIMEOUT_SECONDS) as client:
            return await client.post(url, json=payload, headers=headers)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        return SendResult("retry", error_code="connection")
    except httpx.HTTPError:
        # It may have arrived, and neither API can tell a repeat from a new message.
        return SendResult("unknown", error_code="no_answer")


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


async def send_whatsapp(
    settings: Settings, to: str, *, text: str | None = None, template: dict[str, Any] | None = None
) -> SendResult:
    """Send free text, or an approved template outside the 24-hour window."""
    payload: dict[str, Any] = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": to,
    }
    if template is not None:
        payload |= {"type": "template", "template": template}
    else:
        payload |= {"type": "text", "text": {"preview_url": False, "body": text or ""}}
    response = await _post(
        f"https://graph.facebook.com/{settings.WHATSAPP_API_VERSION.strip()}"
        f"/{settings.WHATSAPP_PHONE_NUMBER_ID.strip()}/messages",
        payload,
        {"Authorization": f"Bearer {settings.WHATSAPP_ACCESS_TOKEN.strip()}"},
    )
    if isinstance(response, SendResult):
        return response
    data = _json_object(response)
    if response.is_success:
        messages = data.get("messages")
        first = _object(messages[0]) if isinstance(messages, list) and messages else {}
        return SendResult("sent", external_id=str(first["id"]) if first.get("id") else None)
    code = _object(data.get("error")).get("code")
    retry = (
        response.status_code == 429
        or response.status_code >= 500
        or code in _WHATSAPP_RETRY_CODES
    )
    return SendResult(
        "retry" if retry else "failed", error_code=str(code or f"http_{response.status_code}")
    )


async def _call_telegram(settings: Settings, method: str, payload: dict[str, Any]) -> SendResult:
    response = await _post(
        f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN.strip()}/{method}", payload, {}
    )
    if isinstance(response, SendResult):
        return response
    data = _json_object(response)
    if response.is_success and data.get("ok"):
        message_id = _object(data.get("result")).get("message_id")
        return SendResult("sent", external_id=str(message_id) if message_id else None)
    retry_after = _object(data.get("parameters")).get("retry_after")
    retry = response.status_code == 429 or response.status_code >= 500
    return SendResult(
        "retry" if retry else "failed",
        error_code=f"http_{response.status_code}",
        retry_after=float(retry_after) if isinstance(retry_after, int | float) else None,
    )


async def send_telegram(settings: Settings, chat_id: str, text: str) -> SendResult:
    """Send plain text to one Telegram chat."""
    return await _call_telegram(settings, "sendMessage", {"chat_id": int(chat_id), "text": text})


async def register_telegram_webhook(settings: Settings) -> SendResult:
    """Tell Telegram where to deliver messages. Repeating it is safe."""
    base_url = settings.PUBLIC_BASE_URL.strip().rstrip("/")
    return await _call_telegram(
        settings,
        "setWebhook",
        {
            "url": f"{base_url}/api/webhooks/telegram",
            "secret_token": telegram_webhook_secret(settings),
            "allowed_updates": ["message"],
        },
    )
