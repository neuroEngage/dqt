"""Fernet-backed SecretVault with MultiFernet key rotation (T2.1)."""

from __future__ import annotations

from collections.abc import Sequence

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError


class FernetSecretVault:
    """Encrypts and decrypts secrets using ``cryptography.fernet.MultiFernet``.

    Keys are ordered newest-first. ``encrypt`` always uses the newest key;
    ``decrypt`` accepts tokens encrypted with any configured key; ``rotate``
    re-encrypts an older token under the newest key.
    """

    def __init__(self, keys: Sequence[str]) -> None:
        cleaned = [k.strip() for k in keys if k.strip()]
        if not cleaned:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "At least one Fernet key is required for SecretVault",
            )
        try:
            fernets = [Fernet(k.encode("ascii")) for k in cleaned]
        except (ValueError, TypeError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Invalid Fernet key configuration",
            ) from exc
        self._mf = MultiFernet(fernets)

    def encrypt(self, plaintext: str) -> str:
        """Encrypt ``plaintext`` using the primary (newest) Fernet key."""
        return self._mf.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        """Decrypt ``token`` using any configured Fernet key."""
        try:
            return self._mf.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError, UnicodeError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Secret could not be decrypted",
            ) from exc

    def rotate(self, token: str) -> str:
        """Re-encrypt ``token`` under the newest Fernet key."""
        try:
            return self._mf.rotate(token.encode("ascii")).decode("ascii")
        except (InvalidToken, ValueError, UnicodeError) as exc:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Secret could not be rotated",
            ) from exc
