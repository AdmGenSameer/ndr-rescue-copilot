"""Structured JSON logging with automatic PII and credential scrubbing."""

import json
import logging
import os
import re
import sys
from datetime import datetime, timezone

from app.core.config import get_settings

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]+=*")
_KV_SECRET_RE = re.compile(
    r'(?i)(["\']?(?:tms_api_key|x-api-key|api_key|authorization|x-webhook-secret|ops_api_token)["\']?\s*[:=]\s*["\']?)([^"\'\s,&}]+)'
)
_KNOWN_KEY_PREFIX_RE = re.compile(r"\b(?:dlv_|AIza|sk-)[A-Za-z0-9_\-]{8,}\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
_INDIAN_PHONE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+?91[\s\-]?|0)?[6-9]\d{4}[\s\-]?\d{5}(?![A-Za-z0-9])"
)
_INDIAN_PHONE_334_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:\+?91[\s\-]?|0)?[6-9]\d{2}[\s\-]\d{3}[\s\-]\d{4}(?![A-Za-z0-9])"
)

_ENV_SECRET_VARS = (
    "TMS_API_KEY",
    "TEXT_LLM_API_KEY",
    "GEMINI_API_KEY",
    "OPS_API_TOKEN",
    "TMS_WEBHOOK_SECRET",
    "TELEGRAM_BOT_TOKEN",
    "WHATSAPP_ACCESS_TOKEN",
    "WHATSAPP_APP_SECRET",
    "WHATSAPP_VERIFY_TOKEN",
)


# The last path segment is what authenticates TMS webhook deliveries.
_WEBHOOK_PATH_RE = re.compile(r"(/api/webhooks/tms/)[^\s?\"']+")

# Telegram puts the bot token in the URL, which the HTTP client logs.
_TELEGRAM_TOKEN_RE = re.compile(r"\b(bot)?\d{6,}:[A-Za-z0-9_\-]{30,}")


def scrub_pii(text: str) -> str:
    """Redact phone numbers, emails, bearer tokens, and API key secrets from log text."""
    if not text:
        return text

    scrubbed = _BEARER_RE.sub("Bearer [REDACTED]", text)
    scrubbed = _KV_SECRET_RE.sub(r"\1[REDACTED]", scrubbed)
    scrubbed = _KNOWN_KEY_PREFIX_RE.sub("[REDACTED_KEY]", scrubbed)
    scrubbed = _WEBHOOK_PATH_RE.sub(r"\1[REDACTED]", scrubbed)

    scrubbed = _TELEGRAM_TOKEN_RE.sub("[REDACTED_BOT_TOKEN]", scrubbed)

    for var_name in _ENV_SECRET_VARS:
        secret_val = os.environ.get(var_name, "").strip()
        if len(secret_val) >= 8 and secret_val in scrubbed:
            scrubbed = scrubbed.replace(secret_val, "[REDACTED]")

    scrubbed = _EMAIL_RE.sub("[EMAIL]", scrubbed)
    scrubbed = _INDIAN_PHONE_334_RE.sub("[PHONE]", scrubbed)
    scrubbed = _INDIAN_PHONE_RE.sub("[PHONE]", scrubbed)
    return scrubbed


class JsonPiiScrubbingFormatter(logging.Formatter):
    """Formats log records as single-line JSON with all messages PII-scrubbed."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": scrub_pii(record.getMessage()),
        }
        if record.exc_info:
            payload["exception"] = scrub_pii(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str | None = None) -> None:
    """Configure root logger with PII-scrubbed structured JSON output."""
    effective_level = (level or get_settings().LOG_LEVEL or "INFO").upper()
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonPiiScrubbingFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, effective_level, logging.INFO))
