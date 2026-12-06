"""Pure payload validation and monotonic progress helpers."""

from __future__ import annotations

import re
from typing import Any

from pydantic import SecretStr

from dq.platform.errors import validation_error

_FORBIDDEN_KEY_SUBSTRINGS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "fernet",
    "dsn",
    "connection_string",
    "broker_url",
)

_URL_WITH_CREDENTIALS_RE = re.compile(r"://[^:/@\s]+:[^@\s]+@")


def _check_value(key: str, value: Any) -> None:
    lower_key = key.lower()
    if any(forbidden in lower_key for forbidden in _FORBIDDEN_KEY_SUBSTRINGS):
        raise validation_error(
            f"Job payload must not contain sensitive key '{key}'",
            {"key": key},
        )
    if isinstance(value, SecretStr):
        raise validation_error(
            f"Job payload must not contain SecretStr for key '{key}'",
            {"key": key},
        )
    if isinstance(value, str) and _URL_WITH_CREDENTIALS_RE.search(value):
        raise validation_error(
            f"Job payload must not contain credentials in URL for key '{key}'",
            {"key": key},
        )
    if isinstance(value, dict):
        for sub_k, sub_v in value.items():
            _check_value(str(sub_k), sub_v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_value(key, item)


def validate_job_payload(payload: dict[str, Any]) -> None:
    """Validate that a job payload carries IDs/parameters only and never secrets.

    Raises AppError(VALIDATION_ERROR) if any sensitive key, SecretStr, or URL with
    embedded credentials is detected.
    """
    for k, v in payload.items():
        _check_value(str(k), v)


def clamp_monotonic_progress(current_pct: float, reported_pct: float) -> float:
    """Clamp *reported_pct* to [0.0, 100.0] and never decrease below *current_pct*."""
    clamped = max(0.0, min(100.0, float(reported_pct)))
    return max(float(current_pct), clamped)
