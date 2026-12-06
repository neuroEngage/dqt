"""Structured application errors and HTTP status mapping."""

from __future__ import annotations

from typing import Any

from dq.contracts.enums import ErrorCode

ERROR_STATUS_MAP: dict[ErrorCode, int] = {
    ErrorCode.SSL_CERT_VERIFY_FAILED: 502,
    ErrorCode.AUTH_FAILED: 401,
    ErrorCode.HOST_UNREACHABLE: 502,
    ErrorCode.CONNECTION_TIMEOUT: 504,
    ErrorCode.DATABASE_NOT_FOUND: 404,
    ErrorCode.SOURCE_NOT_READ_ONLY: 400,
    ErrorCode.FILE_TOO_LARGE: 413,
    ErrorCode.FILE_ENCODING_UNSUPPORTED: 400,
    ErrorCode.FILE_PARSE_FAILED: 400,
    ErrorCode.UNSUPPORTED_FORMAT: 415,
    ErrorCode.SQL_NOT_ALLOWED: 400,
    ErrorCode.QUERY_TIMEOUT: 504,
    ErrorCode.VALIDATION_ERROR: 422,
    ErrorCode.NOT_FOUND: 404,
    ErrorCode.CONFLICT: 409,
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.MAKER_CHECKER_VIOLATION: 403,
    ErrorCode.INVALID_STATE_TRANSITION: 409,
    ErrorCode.JOB_CANCELLED: 499,
    ErrorCode.INTERNAL: 500,
}


class AppError(Exception):
    """Domain/service error translated to the API error envelope."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.details = details or {}
        super().__init__(message)

    @property
    def http_status(self) -> int:
        """Return the HTTP status code for this error."""
        return ERROR_STATUS_MAP.get(self.code, 500)

    def to_dict(self, request_id: str | None = None) -> dict[str, Any]:
        """Serialize to the API error envelope."""
        return {
            "code": self.code.value,
            "message": self.message,
            "details": self.details,
            "request_id": request_id,
        }


def not_found(resource: str, resource_id: str | None = None) -> AppError:
    """Construct a NOT_FOUND error."""
    details = {"resource": resource}
    if resource_id is not None:
        details["id"] = resource_id
    return AppError(ErrorCode.NOT_FOUND, f"{resource} not found", details)


def validation_error(message: str, details: dict[str, Any] | None = None) -> AppError:
    """Construct a VALIDATION_ERROR."""
    return AppError(ErrorCode.VALIDATION_ERROR, message, details)


def forbidden(
    message: str = "Permission denied", details: dict[str, Any] | None = None
) -> AppError:
    """Construct a FORBIDDEN error."""
    return AppError(ErrorCode.FORBIDDEN, message, details)


def unauthenticated(message: str = "Authentication required") -> AppError:
    """Construct an UNAUTHENTICATED error."""
    return AppError(ErrorCode.UNAUTHENTICATED, message)


def conflict(message: str, details: dict[str, Any] | None = None) -> AppError:
    """Construct a CONFLICT error."""
    return AppError(ErrorCode.CONFLICT, message, details)


def maker_checker_violation(
    message: str = "Approver must differ from proposer",
) -> AppError:
    """Construct a MAKER_CHECKER_VIOLATION error."""
    return AppError(ErrorCode.MAKER_CHECKER_VIOLATION, message)


def invalid_state_transition(current: str, target: str) -> AppError:
    """Construct an INVALID_STATE_TRANSITION error."""
    return AppError(
        ErrorCode.INVALID_STATE_TRANSITION,
        f"Cannot transition from {current} to {target}",
        {"current": current, "target": target},
    )
