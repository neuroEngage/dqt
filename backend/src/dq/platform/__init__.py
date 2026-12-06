"""Shared platform utilities (config, errors, logging, clock, ids, hashing, db)."""

from dq.platform.clock import FixedClock, SystemClock
from dq.platform.config import ConfigError, Settings, load_settings
from dq.platform.db import (
    NAMING_CONVENTION,
    Base,
    TimestampMixin,
    create_metadata_engine,
    create_session_factory,
    session_scope,
)
from dq.platform.errors import (
    ERROR_STATUS_MAP,
    AppError,
    conflict,
    forbidden,
    invalid_state_transition,
    maker_checker_violation,
    not_found,
    unauthenticated,
    validation_error,
)
from dq.platform.hashing import canonical_json, sha256_canonical, sha256_text
from dq.platform.ids import new_id
from dq.platform.logging import (
    bind_job_id,
    bind_request_id,
    clear_log_context,
    configure_logging,
    get_logger,
    get_request_id,
    redact_string,
    redact_value,
)

__all__ = [
    "ERROR_STATUS_MAP",
    "NAMING_CONVENTION",
    "AppError",
    "Base",
    "ConfigError",
    "FixedClock",
    "Settings",
    "SystemClock",
    "TimestampMixin",
    "bind_job_id",
    "bind_request_id",
    "canonical_json",
    "clear_log_context",
    "configure_logging",
    "conflict",
    "create_metadata_engine",
    "create_session_factory",
    "forbidden",
    "get_logger",
    "get_request_id",
    "invalid_state_transition",
    "load_settings",
    "maker_checker_violation",
    "new_id",
    "not_found",
    "redact_string",
    "redact_value",
    "session_scope",
    "sha256_canonical",
    "sha256_text",
    "unauthenticated",
    "validation_error",
]
