"""Cryptographic helpers for tenant isolation, phone hashing, and secret storage."""

import base64
import hashlib
import re

from cryptography.fernet import Fernet


def hash_tms_key(api_key: str) -> str:
    """Return deterministic 16-char tenant hash prefix for a TMS API key."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:16]


def normalize_phone_digits(phone: str) -> str:
    """Normalize an Indian phone string to canonical digits for hashing."""
    digits = re.sub(r"\D", "", phone)
    if len(digits) == 12 and digits.startswith("91"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        return digits[1:]
    return digits


def hash_phone(phone: str) -> str:
    """Return SHA-256 hex digest of normalized phone digits."""
    normalized = normalize_phone_digits(phone)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _build_fernet(key: str) -> Fernet:
    if not key:
        raise ValueError("DATA_ENCRYPTION_KEY must not be empty")
    raw = key.encode("utf-8")
    try:
        return Fernet(raw)
    except (ValueError, TypeError):
        # Allow passphrase-style dev keys by deriving a deterministic 32-byte Fernet key.
        derived = base64.urlsafe_b64encode(hashlib.sha256(raw).digest())
        return Fernet(derived)


def encrypt_secret(value: str, key: str) -> str:
    """Encrypt a secret string using Fernet symmetric encryption."""
    fernet = _build_fernet(key)
    return fernet.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(token: str, key: str) -> str:
    """Decrypt a Fernet-encrypted secret token."""
    fernet = _build_fernet(key)
    return fernet.decrypt(token.encode("utf-8")).decode("utf-8")
