"""Structured JSON logging with request/job context and secret/PII redaction."""

from __future__ import annotations

import logging
import re
from collections.abc import MutableMapping
from contextvars import ContextVar
from typing import Any

import structlog
from pydantic import SecretStr

_REQUEST_ID: ContextVar[str | None] = ContextVar("dq_request_id", default=None)
_JOB_ID: ContextVar[str | None] = ContextVar("dq_job_id", default=None)

REDACTED = "***REDACTED***"

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "secret_key",
        "secret_keys",
        "token",
        "access_token",
        "refresh_token",
        "session_token",
        "csrf_token",
        "api_key",
        "apikey",
        "authorization",
        "cookie",
        "set-cookie",
        "private_key",
        "fernet_key",
        "metadata_db_url",
        "test_pg_url",
        "broker_url",
    }
)

_EMAIL_RE = re.compile(
    r"\b([A-Za-z0-9._%+-])([A-Za-z0-9._%+-]*)@([A-Za-z0-9.-])([A-Za-z0-9.-]*)\.([A-Za-z]{2,})\b"
)
_LONG_DIGITS_RE = re.compile(r"(?<![A-Za-z0-9-])\d{12,}(?![A-Za-z0-9-])")
_URL_PASS_RE = re.compile(r"(://[^:/@\s]+:)([^@\s]+)(@)")
_BEARER_RE = re.compile(r"\b(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)


def bind_request_id(request_id: str | None) -> None:
    """Bind request_id to the current async/thread context."""
    _REQUEST_ID.set(request_id)


def get_request_id() -> str | None:
    """Return the bound request_id if any."""
    return _REQUEST_ID.get()


def bind_job_id(job_id: str | None) -> None:
    """Bind job_id to the current async/thread context."""
    _JOB_ID.set(job_id)


def clear_log_context() -> None:
    """Clear request_id and job_id from context."""
    _REQUEST_ID.set(None)
    _JOB_ID.set(None)


def redact_string(text: str) -> str:
    """Mask emails, long digit sequences (12+), Bearer tokens, and URL passwords in text."""
    text = _URL_PASS_RE.sub(rf"\1{REDACTED}\3", text)
    text = _BEARER_RE.sub(rf"\1{REDACTED}", text)
    text = _EMAIL_RE.sub(lambda m: f"{m.group(1)}***@{m.group(3)}***.{m.group(5)}", text)
    text = _LONG_DIGITS_RE.sub(lambda m: f"{m.group(0)[:2]}***{m.group(0)[-2:]}", text)
    return text


def redact_value(value: Any, key_hint: str | None = None) -> Any:
    """Recursively redact secrets and PII from log event values."""
    result: Any = value
    if (key_hint is not None and key_hint.lower() in _SENSITIVE_KEYS) or isinstance(
        value, SecretStr
    ):
        result = REDACTED
    elif isinstance(value, dict):
        result = {k: redact_value(v, str(k)) for k, v in value.items()}
    elif isinstance(value, list):
        result = [redact_value(v) for v in value]
    elif isinstance(value, tuple):
        result = tuple(redact_value(v) for v in value)
    elif isinstance(value, str):
        result = redact_string(value)
    return result


def _add_context(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    req_id = _REQUEST_ID.get()
    job_id = _JOB_ID.get()
    if req_id is not None:
        event_dict.setdefault("request_id", req_id)
    if job_id is not None:
        event_dict.setdefault("job_id", job_id)
    return event_dict


def _redact_processor(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    return {k: redact_value(v, str(k)) for k, v in event_dict.items()}


def configure_logging(level: int = logging.INFO) -> None:
    """Configure structlog for JSON output with context injection and redaction."""
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            _add_context,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _redact_processor,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """Return a configured structlog logger."""
    return structlog.get_logger(name)  # type: ignore[no-any-return]
