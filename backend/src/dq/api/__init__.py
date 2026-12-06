"""API composition root, middleware, authentication dependencies, and wiring."""

from dq.api.app import HealthResponse, create_app
from dq.api.auth import (
    CSRF_COOKIE_NAME,
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    require,
    require_csrf,
    require_principal,
    resolve_workspace,
)
from dq.api.middleware import SlidingWindowRateLimiter
from dq.api.wiring import AppContainer, build_container

__all__ = [
    "CSRF_COOKIE_NAME",
    "CSRF_HEADER_NAME",
    "SESSION_COOKIE_NAME",
    "AppContainer",
    "HealthResponse",
    "SlidingWindowRateLimiter",
    "build_container",
    "create_app",
    "require",
    "require_csrf",
    "require_principal",
    "resolve_workspace",
]
