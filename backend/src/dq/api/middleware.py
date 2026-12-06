"""API middleware: request ID, security headers, error envelope, CORS, size limit, rate limit."""

from __future__ import annotations

import re
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from dq.contracts.enums import ErrorCode
from dq.platform.config import Settings
from dq.platform.errors import AppError
from dq.platform.ids import new_id
from dq.platform.logging import bind_request_id, clear_log_context, get_logger, get_request_id

_logger = get_logger("dq.api.middleware")

REQUEST_ID_HEADER = "X-Request-ID"
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_CONN_TEST_RE = re.compile(r"^/api/v1/sources/connections/[^/]+/test$")

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
)

_HTTP_STATUS_TO_ERROR_CODE: dict[int, ErrorCode] = {
    400: ErrorCode.VALIDATION_ERROR,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.VALIDATION_ERROR,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.FILE_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_FORMAT,
    422: ErrorCode.VALIDATION_ERROR,
    429: ErrorCode.CONFLICT,
}


def _extract_request_id(headers: list[tuple[bytes, bytes]]) -> str:
    for name, value in headers:
        if name.lower() == b"x-request-id":
            candidate = value.decode("latin-1").strip()
            if _REQUEST_ID_RE.fullmatch(candidate):
                return candidate
            break
    return new_id()


def _current_request_id(request: Request) -> str:
    req_id = getattr(request.state, "request_id", None) or get_request_id()
    if isinstance(req_id, str) and req_id:
        return req_id
    return new_id()


def error_envelope(
    *,
    code: ErrorCode,
    message: str,
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """Build the standard API error envelope ``{code, message, details, request_id}``."""
    return {
        "code": code.value,
        "message": message,
        "details": details or {},
        "request_id": request_id,
    }


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter keyed by client IP and route."""

    def __init__(
        self,
        *,
        login_limit: int = 20,
        connection_test_limit: int = 15,
        window_seconds: int = 60,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.login_limit = login_limit
        self.connection_test_limit = connection_test_limit
        self.window_seconds = window_seconds
        self._time_fn = time_fn
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(self, key: tuple[str, str], limit: int) -> tuple[bool, int]:
        """Record a hit and return ``(allowed, retry_after_seconds)``."""
        now = self._time_fn()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after
            bucket.append(now)
            return True, 0

    def reset(self) -> None:
        """Clear all recorded hits (useful in tests)."""
        with self._lock:
            self._hits.clear()


class RequestContextMiddleware:
    """ASGI middleware that binds X-Request-ID and injects security headers."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
        request_id = _extract_request_id(headers)
        state = scope.setdefault("state", {})
        if isinstance(state, dict):
            state["request_id"] = request_id
        bind_request_id(request_id)

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw_headers = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower()
                    not in {
                        b"x-request-id",
                        b"x-content-type-options",
                        b"x-frame-options",
                        b"referrer-policy",
                    }
                ]
                raw_headers.append((b"x-request-id", request_id.encode("ascii")))
                raw_headers.extend(SECURITY_HEADERS)
                message = {**message, "headers": raw_headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        finally:
            clear_log_context()


class BodySizeLimitMiddleware:
    """ASGI middleware rejecting oversized Content-Length before buffering any body."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers: list[tuple[bytes, bytes]] = list(scope.get("headers", []))
        request_id = _get_scope_request_id(scope)

        for name, value in headers:
            if name.lower() == b"content-length":
                raw_len = value.decode("latin-1").strip()
                try:
                    content_length = int(raw_len)
                except ValueError:
                    resp = JSONResponse(
                        status_code=422,
                        content=error_envelope(
                            code=ErrorCode.VALIDATION_ERROR,
                            message="Invalid Content-Length header",
                            details={},
                            request_id=request_id,
                        ),
                    )
                    await resp(scope, receive, send)
                    return

                if content_length < 0:
                    resp = JSONResponse(
                        status_code=422,
                        content=error_envelope(
                            code=ErrorCode.VALIDATION_ERROR,
                            message="Negative Content-Length header",
                            details={},
                            request_id=request_id,
                        ),
                    )
                    await resp(scope, receive, send)
                    return

                if content_length > self.max_body_bytes:
                    msg = f"Request body exceeds maximum size of {self.max_body_bytes} bytes"
                    resp = JSONResponse(
                        status_code=413,
                        content=error_envelope(
                            code=ErrorCode.FILE_TOO_LARGE,
                            message=msg,
                            details={
                                "max_bytes": self.max_body_bytes,
                                "content_length": content_length,
                            },
                            request_id=request_id,
                        ),
                    )
                    await resp(scope, receive, send)
                    return
                break

        await self.app(scope, receive, send)


class RateLimitMiddleware:
    """ASGI middleware enforcing rate limits on login and connection test endpoints."""

    def __init__(self, app: ASGIApp, *, limiter: SlidingWindowRateLimiter) -> None:
        self.app = app
        self.limiter = limiter

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        method = str(scope.get("method", "GET")).upper()
        path = str(scope.get("path", ""))

        route_key: str | None = None
        limit = 0
        if method == "POST" and path == "/api/v1/auth/login":
            route_key = "auth:login"
            limit = self.limiter.login_limit
        elif method == "POST" and _CONN_TEST_RE.fullmatch(path):
            route_key = "sources:connection_test"
            limit = self.limiter.connection_test_limit

        if route_key is not None:
            client = scope.get("client")
            client_ip = client[0] if isinstance(client, (tuple, list)) and client else "unknown"
            allowed, retry_after = self.limiter.check((client_ip, route_key), limit)
            if not allowed:
                request_id = _get_scope_request_id(scope)
                resp = JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                    content=error_envelope(
                        code=ErrorCode.CONFLICT,
                        message="Rate limit exceeded",
                        details={"retry_after_seconds": retry_after},
                        request_id=request_id,
                    ),
                )
                await resp(scope, receive, send)
                return

        await self.app(scope, receive, send)


def _get_scope_request_id(scope: Scope) -> str | None:
    state = scope.get("state")
    if isinstance(state, dict):
        req_id = state.get("request_id")
        if isinstance(req_id, str):
            return req_id
    return get_request_id()


def register_exception_handlers(app: FastAPI) -> None:
    """Register exception handlers that format every error into the standard envelope."""

    @app.exception_handler(AppError)
    async def handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.http_status,
            content=exc.to_dict(request_id=_current_request_id(request)),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": str(err.get("msg", "Invalid value")),
                "type": str(err.get("type", "validation_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=error_envelope(
                code=ErrorCode.VALIDATION_ERROR,
                message="Request validation failed",
                details={"errors": sanitized_errors},
                request_id=_current_request_id(request),
            ),
        )

    server_error_min = 500

    @app.exception_handler(StarletteHTTPException)
    async def handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        status_code = exc.status_code
        is_server_error = status_code >= server_error_min
        code = _HTTP_STATUS_TO_ERROR_CODE.get(
            status_code,
            ErrorCode.INTERNAL if is_server_error else ErrorCode.VALIDATION_ERROR,
        )
        message = "Internal server error" if is_server_error else str(exc.detail)
        return JSONResponse(
            status_code=status_code,
            content=error_envelope(
                code=code,
                message=message,
                details={},
                request_id=_current_request_id(request),
            ),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        _logger.exception("unhandled_api_exception", exc_type=type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content=error_envelope(
                code=ErrorCode.INTERNAL,
                message="Internal server error",
                details={},
                request_id=_current_request_id(request),
            ),
        )


def configure_middleware(
    app: FastAPI,
    settings: Settings,
    *,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> SlidingWindowRateLimiter:
    """Attach CORS, rate limit, body-size limit, security headers, and request-id middlewares."""
    limiter = rate_limiter or SlidingWindowRateLimiter()
    max_body_bytes = settings.max_upload_mb * 1024 * 1024

    # Starlette executes middlewares in reverse order of add_middleware().
    # Execution order: RequestContext -> CORS -> BodySizeLimit -> RateLimit -> app
    app.add_middleware(RateLimitMiddleware, limiter=limiter)
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=max_body_bytes)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"],
        allow_headers=["Content-Type", "X-CSRF-Token", "X-Request-ID"],
        expose_headers=["X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)
    register_exception_handlers(app)
    return limiter


__all__ = [
    "REQUEST_ID_HEADER",
    "SECURITY_HEADERS",
    "BodySizeLimitMiddleware",
    "RateLimitMiddleware",
    "RequestContextMiddleware",
    "SlidingWindowRateLimiter",
    "configure_middleware",
    "error_envelope",
    "register_exception_handlers",
]
