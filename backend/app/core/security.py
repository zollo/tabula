"""Password hashing, session JWTs and secret encryption (zollo_platform)."""
from __future__ import annotations

import uuid
from typing import Any

from zollo_platform.secretbox import SecretBox
from zollo_platform.security import TokenIssuer, hash_password, verify_password

from app.config import settings

__all__ = [
    "SecretDecryptionError",
    "create_access_token",
    "decode_access_token",
    "decrypt_secret",
    "encrypt_secret",
    "hash_password",
    "verify_password",
]

_tokens = TokenIssuer(
    settings.secret_key,
    algorithm=settings.jwt_algorithm,
    expire_minutes=settings.access_token_expire_minutes,
)


def create_access_token(subject: str | uuid.UUID, extra: dict[str, Any] | None = None) -> str:
    return _tokens.create(subject, extra)


def decode_access_token(token: str) -> dict[str, Any]:
    return _tokens.decode(token)


class SecretDecryptionError(Exception):
    """A stored secret can't be decrypted (usually SECRET_KEY was rotated)."""


# Same key derivation as before the platform switch ("tabula-secret"), so saved platform
# credentials and browser sessions stay readable. Rotating SECRET_KEY invalidates them.
_box = SecretBox(settings.secret_key, context="tabula-secret")


def encrypt_secret(plain: str) -> str:
    return _box.encrypt(plain)


def decrypt_secret(token: str) -> str:
    plain = _box.decrypt(token)
    if plain is None:
        raise SecretDecryptionError("Stored secret could not be decrypted")
    return plain
