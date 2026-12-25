"""Versioned HKDF-Fernet encryption for secrets persisted in the application database (A2AB-16)."""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import get_settings

PREFIX_V1 = "enc:"
PREFIX_V2 = "enc:v2:"
PREFIX = PREFIX_V1
DEFAULT_KID = "k1"
_PREV_KEYS_ENV = "SECURITY_ENCRYPTION_KEYS_PREV"
_ACTIVE_KID_ENV = "SECURITY_ENCRYPTION_KEY_ID"


class SecretIntegrityError(RuntimeError):
    """Raised when a persisted secret is unencrypted plaintext or fails authenticated decryption."""


def _primary_raw_key() -> str:
    raw_key = get_settings().security.encryption_key
    if not raw_key:
        raise RuntimeError("SECURITY_ENCRYPTION_KEY is required for persisted secrets")
    return raw_key


def _active_kid() -> str:
    kid = (os.getenv(_ACTIVE_KID_ENV) or DEFAULT_KID).strip()
    if not kid or ":" in kid or len(kid) > 16:
        return DEFAULT_KID
    return kid


def _previous_raw_keys() -> list[str]:
    raw = os.getenv(_PREV_KEYS_ENV, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _fernet_v1(raw_key: str) -> Fernet:
    key = base64.urlsafe_b64encode(hashlib.sha256(raw_key.encode("utf-8")).digest())
    return Fernet(key)


def _fernet_v2(raw_key: str, kid: str) -> Fernet:
    hkdf = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b"adrs-persisted-secret-v2",
        info=f"adrs-fernet-v2:{kid}".encode("utf-8"),
    )
    derived = hkdf.derive(raw_key.encode("utf-8"))
    return Fernet(base64.urlsafe_b64encode(derived))


def is_encrypted_secret(value: str | None) -> bool:
    return bool(value and (value.startswith(PREFIX_V2) or value.startswith(PREFIX_V1)))


def encrypt_secret(value: str) -> str:
    """Encrypt plaintext using versioned HKDF-derived Fernet (`enc:v2:<kid>:<token>`)."""
    if not value:
        return value
    if value.startswith(PREFIX_V2):
        return value
    if value.startswith(PREFIX_V1):
        # Upgrade legacy v1 ciphertext transparently when re-encrypting.
        value = decrypt_secret(value)
    kid = _active_kid()
    token = _fernet_v2(_primary_raw_key(), kid).encrypt(value.encode("utf-8")).decode("ascii")
    return f"{PREFIX_V2}{kid}:{token}"


def decrypt_secret(value: str | None) -> str:
    """Decrypt a persisted secret; rejects unencrypted plaintext instead of failing open."""
    if not value:
        return ""
    raw_keys = [_primary_raw_key(), *_previous_raw_keys()]

    if value.startswith(PREFIX_V2):
        rest = value[len(PREFIX_V2) :]
        if ":" not in rest:
            raise SecretIntegrityError("Malformed v2 encrypted secret header")
        kid, token = rest.split(":", 1)
        for raw_key in raw_keys:
            try:
                return _fernet_v2(raw_key, kid).decrypt(token.encode("ascii")).decode("utf-8")
            except InvalidToken:
                continue
        raise SecretIntegrityError("Persisted v2 secret cannot be decrypted with configured keys")

    if value.startswith(PREFIX_V1):
        token = value[len(PREFIX_V1) :]
        for raw_key in raw_keys:
            try:
                return _fernet_v1(raw_key).decrypt(token.encode("ascii")).decode("utf-8")
            except InvalidToken:
                continue
        raise SecretIntegrityError("Persisted v1 secret cannot be decrypted with configured keys")

    raise SecretIntegrityError("Unencrypted plaintext secret rejected by decrypt_secret")
