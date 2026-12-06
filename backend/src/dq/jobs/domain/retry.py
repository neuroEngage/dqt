"""Pure retry policy and error classification for background jobs."""

from __future__ import annotations

import errno
from dataclasses import dataclass

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError

_TRANSIENT_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.CONNECTION_TIMEOUT,
        ErrorCode.HOST_UNREACHABLE,
        ErrorCode.QUERY_TIMEOUT,
    }
)

_PERMANENT_ERROR_CODES: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.VALIDATION_ERROR,
        ErrorCode.FORBIDDEN,
        ErrorCode.UNAUTHENTICATED,
        ErrorCode.MAKER_CHECKER_VIOLATION,
        ErrorCode.NOT_FOUND,
        ErrorCode.CONFLICT,
        ErrorCode.INVALID_STATE_TRANSITION,
        ErrorCode.JOB_CANCELLED,
        ErrorCode.SQL_NOT_ALLOWED,
        ErrorCode.FILE_TOO_LARGE,
        ErrorCode.FILE_ENCODING_UNSUPPORTED,
        ErrorCode.FILE_PARSE_FAILED,
        ErrorCode.UNSUPPORTED_FORMAT,
        ErrorCode.SOURCE_NOT_READ_ONLY,
        ErrorCode.AUTH_FAILED,
        ErrorCode.DATABASE_NOT_FOUND,
        ErrorCode.SSL_CERT_VERIFY_FAILED,
        ErrorCode.INTERNAL,
    }
)

_TRANSIENT_ERRNOS: frozenset[int] = frozenset(
    {
        errno.ECONNRESET,
        errno.ECONNABORTED,
        errno.ECONNREFUSED,
        errno.ETIMEDOUT,
        errno.EPIPE,
    }
)

_TRANSIENT_MESSAGE_MARKERS: tuple[str, ...] = (
    "deadlock detected",
    "deadlock",
    "connection reset",
    "server closed the connection",
    "terminating connection",
    "could not serialize access",
    "lock wait timeout",
)


def is_transient_error(exc: BaseException) -> bool:
    """Return True if *exc* is a transient failure that is safe to retry.

    Validation, permission, state-transition, and cancellation errors never retry.
    Connection resets, deadlocks, and timeouts are classified as transient.
    """
    if isinstance(exc, AppError):
        if exc.code in _PERMANENT_ERROR_CODES:
            return False
        return exc.code in _TRANSIENT_ERROR_CODES

    if isinstance(exc, (ValueError, TypeError, KeyError, PermissionError)):
        return False

    if isinstance(
        exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)
    ):
        return True

    if isinstance(exc, OSError) and exc.errno in _TRANSIENT_ERRNOS:
        return True

    msg = str(exc).lower()
    return any(marker in msg for marker in _TRANSIENT_MESSAGE_MARKERS)


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Exponential backoff retry policy with a hard delay cap."""

    max_attempts: int = 3
    base_delay_s: float = 0.5
    max_delay_s: float = 30.0
    backoff_factor: float = 2.0

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be >= 1")
        if self.base_delay_s < 0:
            raise ValueError("base_delay_s must be >= 0")
        if self.max_delay_s < 0:
            raise ValueError("max_delay_s must be >= 0")
        if self.backoff_factor < 1.0:
            raise ValueError("backoff_factor must be >= 1.0")

    def should_retry(self, exc: BaseException, attempt: int) -> bool:
        """Return True when *attempt* (< max_attempts) failed with a transient error."""
        if attempt >= self.max_attempts:
            return False
        return is_transient_error(exc)

    def delay_for_attempt(self, attempt: int) -> float:
        """Return the capped exponential backoff delay in seconds for *attempt* (1-based)."""
        if attempt < 1:
            return 0.0
        raw = self.base_delay_s * (self.backoff_factor ** (attempt - 1))
        return float(min(self.max_delay_s, raw))
