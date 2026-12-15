"""Small helpers for sensitive fields stored by PaySplit.

KYC_ENCRYPTION_KEY must be base64 for exactly 32 random bytes. Never use a
fallback key: changing hosts or losing the key must fail closed, not expose IDs.
"""
from __future__ import annotations

import base64
import binascii
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class EncryptionConfigurationError(RuntimeError):
    pass


def _key() -> bytes:
    raw = os.environ.get("KYC_ENCRYPTION_KEY", "").strip()
    try:
        key = base64.b64decode(raw, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise EncryptionConfigurationError("KYC encryption is not configured. Set KYC_ENCRYPTION_KEY to base64-encoded 32-byte key material.") from exc
    if len(key) != 32:
        raise EncryptionConfigurationError("KYC encryption is not configured. KYC_ENCRYPTION_KEY must decode to exactly 32 bytes.")
    return key


def seal_identifier(value: str) -> str:
    """Encrypt an identifier using a random nonce and versioned base64 envelope."""
    nonce = os.urandom(12)
    ciphertext = AESGCM(_key()).encrypt(nonce, value.encode("utf-8"), b"paysplit-kyc-id:v1")
    return "v1:" + base64.urlsafe_b64encode(nonce + ciphertext).decode("ascii")


def open_identifier(token: str) -> str:
    """Decrypt only a versioned PaySplit identifier envelope."""
    if not isinstance(token, str) or not token.startswith("v1:"):
        raise EncryptionConfigurationError("The stored identity verification needs to be restarted.")
    try:
        raw = base64.urlsafe_b64decode(token[3:].encode("ascii"))
        if len(raw) < 12 + 16:
            raise ValueError("short encrypted value")
        value = AESGCM(_key()).decrypt(raw[:12], raw[12:], b"paysplit-kyc-id:v1")
        return value.decode("utf-8")
    except EncryptionConfigurationError:
        raise
    except Exception as exc:
        raise EncryptionConfigurationError("The stored identity verification cannot be decrypted. Restart verification using the configured key.") from exc
