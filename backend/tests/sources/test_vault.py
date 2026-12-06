"""Tests for FernetSecretVault and MultiFernet key rotation (T2.1)."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError
from dq.sources.adapters.vault import FernetSecretVault


@pytest.mark.unit
def test_vault_encrypt_decrypt_and_rotation() -> None:
    old_key = Fernet.generate_key().decode("ascii")
    new_key = Fernet.generate_key().decode("ascii")

    v1 = FernetSecretVault([old_key])
    token_v1 = v1.encrypt("s3cr3t@p@ss:/?#%ü")
    assert "s3cr3t" not in token_v1
    assert v1.decrypt(token_v1) == "s3cr3t@p@ss:/?#%ü"

    # MultiFernet with newest key first decrypts old tokens and rotates them
    v2 = FernetSecretVault([new_key, old_key])
    assert v2.decrypt(token_v1) == "s3cr3t@p@ss:/?#%ü"

    rotated = v2.rotate(token_v1)
    assert rotated != token_v1
    assert v2.decrypt(rotated) == "s3cr3t@p@ss:/?#%ü"

    # After retiring old_key, rotated token still decrypts with new_key only
    v2_only = FernetSecretVault([new_key])
    assert v2_only.decrypt(rotated) == "s3cr3t@p@ss:/?#%ü"
    with pytest.raises(AppError) as exc_info:
        v2_only.decrypt(token_v1)
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_vault_rejects_empty_or_invalid_keys() -> None:
    with pytest.raises(AppError) as exc1:
        FernetSecretVault([])
    assert exc1.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError) as exc2:
        FernetSecretVault(["not-a-fernet-key"])
    assert exc2.value.code == ErrorCode.VALIDATION_ERROR
