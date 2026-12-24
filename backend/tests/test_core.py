"""Tests for Task 1 core config, crypto, hashing, and PII scrubbing."""

import json
import logging

from cryptography.fernet import Fernet

from app.core.config import Settings, effective_text_llm_api_key, get_settings
from app.core.crypto import decrypt_secret, encrypt_secret, hash_phone, hash_tms_key
from app.core.logging import configure_logging, scrub_pii


def test_scrub_pii_masks_phones_emails_and_bearer_tokens() -> None:
    sample = (
        "Customer +91 98765-43210 or 9167021521 (email: kavya.sharma@example.com) "
        "auth Authorization: Bearer secret-jwt-token_123.abc "
        "tms_api_key=dlv_live_9988776655"
    )
    scrubbed = scrub_pii(sample)

    assert "98765" not in scrubbed
    assert "43210" not in scrubbed
    assert "9167021521" not in scrubbed
    assert "kavya.sharma@example.com" not in scrubbed
    assert "secret-jwt-token_123.abc" not in scrubbed
    assert "dlv_live_9988776655" not in scrubbed

    # Ensure non-PII AWB IDs and 6-digit pincodes are not corrupted
    safe_text = "AWB DLVSAMPLE100000 pincode 560038 status open"
    assert scrub_pii(safe_text) == safe_text

    # Verify configure_logging emits PII-scrubbed JSON
    configure_logging()
    root_logger = logging.getLogger()
    assert len(root_logger.handlers) >= 1
    formatter = root_logger.handlers[0].formatter
    assert formatter is not None
    record = logging.LogRecord(
        name="test.logger",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Call from +919876543210 email test@foo.in Bearer abc123xyz",
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    payload = json.loads(formatted)
    assert "9876543210" not in payload["message"]
    assert "test@foo.in" not in payload["message"]
    assert "abc123xyz" not in payload["message"]


def test_fernet_roundtrip_and_hash_determinism() -> None:
    key = Fernet.generate_key().decode("utf-8")
    secret = "tms_tenant_secret_abc123"

    token = encrypt_secret(secret, key)
    assert token != secret
    assert decrypt_secret(token, key) == secret

    assert hash_tms_key("my-tms-key") == hash_tms_key("my-tms-key")
    assert len(hash_tms_key("my-tms-key")) == 16
    assert hash_tms_key("key-a") != hash_tms_key("key-b")

    assert hash_phone("+91 98765-43210") == hash_phone("9876543210")
    assert hash_phone("09876543210") == hash_phone("919876543210")
    assert hash_phone("9876543210") != hash_phone("9876543211")


def test_effective_text_llm_api_key_prefers_override_then_gemini() -> None:
    get_settings.cache_clear()
    defaults = Settings(_env_file=None)
    assert defaults.TMS_RATE_LIMIT_RPM == 28
    assert defaults.ENABLE_EVAL_HOOKS is False
    assert defaults.TEXT_LLM_MODEL == ""
    assert defaults.VOICE_LIVE_MODEL == ""
    assert defaults.LLM_INPUT_INR_PER_1M == 0.0
    assert defaults.LLM_OUTPUT_INR_PER_1M == 0.0
    assert defaults.VOICE_INR_PER_MIN == 0.0
    assert defaults.REMINDER_AFTER_SECONDS == 1800
    assert defaults.VOICE_AFTER_SECONDS == 3600
    assert defaults.POLL_INTERVAL_SECONDS == 30

    both = Settings(_env_file=None, TEXT_LLM_API_KEY="override-key", GEMINI_API_KEY="gemini-key")
    assert effective_text_llm_api_key(both) == "override-key"

    fallback = Settings(_env_file=None, TEXT_LLM_API_KEY="", GEMINI_API_KEY="gemini-key")
    assert effective_text_llm_api_key(fallback) == "gemini-key"
