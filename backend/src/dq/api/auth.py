"""Authentication, CSRF, RBAC permission, and workspace resolution dependencies (T8.3)."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from typing import Annotated

from fastapi import Cookie, Depends, Header, Request

from dq.contracts.enums import Environment, ErrorCode, Permission
from dq.contracts.models import Id, Principal
from dq.contracts.ports import Authorizer
from dq.identity import IdentityProvider
from dq.platform.errors import AppError, forbidden, not_found, unauthenticated

SESSION_COOKIE_NAME = "dq_session"
CSRF_COOKIE_NAME = "dq_csrf"
CSRF_HEADER_NAME = "x-csrf-token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_identity_provider() -> IdentityProvider:
    """Dependency placeholder overridden by application wiring."""
    raise AppError(ErrorCode.INTERNAL, "IdentityProvider dependency not configured")


def get_authorizer() -> Authorizer:
    """Dependency placeholder overridden by application wiring."""
    raise AppError(ErrorCode.INTERNAL, "Authorizer dependency not configured")


def require_principal(
    request: Request,
    provider: Annotated[IdentityProvider, Depends(get_identity_provider)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
    dq_csrf: Annotated[str | None, Cookie(alias=CSRF_COOKIE_NAME)] = None,
    x_csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
) -> Principal:
    """Authenticate caller from ``dq_session`` cookie and enforce CSRF on unsafe methods.

    Safe methods (``GET``, ``HEAD``, ``OPTIONS``) validate only the session cookie.
    Unsafe methods additionally require matching ``dq_csrf`` cookie and ``X-CSRF-Token``
    header values. Expired or invalid sessions raise ``UNAUTHENTICATED`` (401).
    """
    if not dq_session:
        raise unauthenticated("Authentication required")

    if request.method.upper() not in SAFE_METHODS:
        if not dq_csrf or not x_csrf_token:
            raise forbidden("Missing CSRF token")
        if not secrets.compare_digest(dq_csrf, x_csrf_token):
            raise forbidden("Invalid CSRF token")
        return provider.validate_session(dq_session, csrf_token=x_csrf_token)

    return provider.validate_session(dq_session)


def require_csrf(
    provider: Annotated[IdentityProvider, Depends(get_identity_provider)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
    dq_csrf: Annotated[str | None, Cookie(alias=CSRF_COOKIE_NAME)] = None,
    x_csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
) -> Principal:
    """Explicitly enforce session authentication and double-submit CSRF verification."""
    if not dq_session:
        raise unauthenticated("Authentication required")
    if not dq_csrf or not x_csrf_token:
        raise forbidden("Missing CSRF token")
    if not secrets.compare_digest(dq_csrf, x_csrf_token):
        raise forbidden("Invalid CSRF token")
    return provider.validate_session(dq_session, csrf_token=x_csrf_token)


def require(
    permission: Permission,
    *,
    environment: Environment | None = None,
) -> Callable[..., Principal]:
    """Build a FastAPI dependency that authenticates and checks ``permission``."""

    def _check_permission(
        principal: Annotated[Principal, Depends(require_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> Principal:
        authorizer.require(principal, permission, environment=environment)
        return principal

    _check_permission.__name__ = f"require_{permission.value.replace(':', '_')}"
    return _check_permission


def resolve_workspace(principal: Principal, workspace_id: Id | None = None) -> Id:
    """Resolve the active workspace id; return 404 for foreign workspaces."""
    if principal.workspace_id is None:
        raise not_found("workspace", workspace_id)
    if workspace_id is not None and workspace_id != principal.workspace_id:
        raise not_found("workspace", workspace_id)
    return principal.workspace_id


__all__ = [
    "CSRF_COOKIE_NAME",
    "CSRF_HEADER_NAME",
    "SAFE_METHODS",
    "SESSION_COOKIE_NAME",
    "get_authorizer",
    "get_identity_provider",
    "require",
    "require_csrf",
    "require_principal",
    "resolve_workspace",
]
