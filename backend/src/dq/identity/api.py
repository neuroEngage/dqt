"""FastAPI router for authentication, workspaces, memberships, and audit log."""

from __future__ import annotations

import secrets
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, Header, Query, Response
from pydantic import BaseModel, ConfigDict, SecretStr

from dq.contracts.enums import ErrorCode, Role
from dq.contracts.models import AuditEvent, Id, Page, Principal
from dq.identity.providers import IdentityProvider
from dq.identity.service import IdentityService, MemberSummary, WorkspaceSummary
from dq.platform.errors import AppError, forbidden, unauthenticated

SESSION_COOKIE_NAME = "dq_session"
CSRF_COOKIE_NAME = "dq_csrf"
CSRF_HEADER_NAME = "x-csrf-token"


def get_identity_provider() -> IdentityProvider:
    """Dependency placeholder overridden by the application wiring or tests."""
    raise AppError(ErrorCode.INTERNAL, "IdentityProvider dependency not configured")


def get_identity_service() -> IdentityService:
    """Dependency placeholder overridden by the application wiring or tests."""
    raise AppError(ErrorCode.INTERNAL, "IdentityService dependency not configured")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str
    password: SecretStr


class LoginResponse(BaseModel):
    principal: Principal
    csrf_token: str


class CreateWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    slug: str | None = None


class SwitchWorkspaceRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    workspace_id: Id


class SetMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: Id
    roles: list[Role]


class AuditVerifyResponse(BaseModel):
    valid: bool


def require_principal(
    provider: Annotated[IdentityProvider, Depends(get_identity_provider)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> Principal:
    """Authenticate the caller from the ``HttpOnly`` session cookie."""
    if not dq_session:
        raise unauthenticated("Authentication required")
    return provider.validate_session(dq_session)


def require_csrf(
    provider: Annotated[IdentityProvider, Depends(get_identity_provider)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
    dq_csrf: Annotated[str | None, Cookie(alias=CSRF_COOKIE_NAME)] = None,
    x_csrf_token: Annotated[str | None, Header(alias=CSRF_HEADER_NAME)] = None,
) -> Principal:
    """Enforce double-submit CSRF cookie + header check for unsafe HTTP methods."""
    if not dq_session:
        raise unauthenticated("Authentication required")
    if not dq_csrf or not x_csrf_token:
        raise forbidden("Missing CSRF token")
    if not secrets.compare_digest(dq_csrf, x_csrf_token):
        raise forbidden("Invalid CSRF token")
    return provider.validate_session(dq_session, csrf_token=x_csrf_token)


router = APIRouter(tags=["identity"])


@router.post("/auth/login", response_model=LoginResponse)
def login(
    body: LoginRequest,
    response: Response,
    service: Annotated[IdentityService, Depends(get_identity_service)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> LoginResponse:
    """Authenticate user, set HttpOnly/Secure/SameSite=Lax session & CSRF cookies."""
    session = service.login(body.email, body.password, previous_token=dq_session)
    csrf_value = session.csrf_token.get_secret_value()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=session.session_token.get_secret_value(),
        httponly=True,
        secure=True,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=csrf_value,
        httponly=False,
        secure=True,
        samesite="lax",
        path="/",
    )
    return LoginResponse(principal=session.principal, csrf_token=csrf_value)


@router.post("/auth/logout", status_code=204)
def logout(
    response: Response,
    principal: Annotated[Principal, Depends(require_csrf)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
    dq_session: Annotated[str | None, Cookie(alias=SESSION_COOKIE_NAME)] = None,
) -> None:
    """Revoke the current session and clear session/CSRF cookies."""
    if dq_session:
        service.logout(dq_session, actor=principal)
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    response.delete_cookie(key=CSRF_COOKIE_NAME, path="/")


@router.get("/auth/me", response_model=Principal)
def me(principal: Annotated[Principal, Depends(require_principal)]) -> Principal:
    """Return the authenticated user's current principal and workspace roles."""
    return principal


@router.get("/workspaces", response_model=list[WorkspaceSummary])
def list_workspaces(
    principal: Annotated[Principal, Depends(require_principal)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> list[WorkspaceSummary]:
    """List workspaces visible to the authenticated user."""
    return service.list_workspaces(principal)


@router.post("/workspaces", response_model=WorkspaceSummary, status_code=201)
def create_workspace(
    body: CreateWorkspaceRequest,
    principal: Annotated[Principal, Depends(require_csrf)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> WorkspaceSummary:
    """Create a new workspace."""
    return service.create_workspace(principal, name=body.name, slug=body.slug)


@router.post("/workspaces/switch", response_model=Principal)
def switch_workspace(
    body: SwitchWorkspaceRequest,
    principal: Annotated[Principal, Depends(require_csrf)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
    dq_session: Annotated[str, Cookie(alias=SESSION_COOKIE_NAME)],
) -> Principal:
    """Switch the active workspace for the current session."""
    return service.switch_workspace(principal, dq_session, body.workspace_id)


@router.get("/workspaces/{workspace_id}/members", response_model=list[MemberSummary])
def list_members(
    workspace_id: Id,
    principal: Annotated[Principal, Depends(require_principal)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> list[MemberSummary]:
    """List members of a workspace."""
    return service.list_members(principal, workspace_id)


@router.post("/workspaces/{workspace_id}/members", response_model=MemberSummary)
def set_member(
    workspace_id: Id,
    body: SetMemberRequest,
    principal: Annotated[Principal, Depends(require_csrf)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> MemberSummary:
    """Add or update a member's roles in a workspace."""
    return service.set_member_roles(principal, workspace_id, body.user_id, body.roles)


@router.delete("/workspaces/{workspace_id}/members/{user_id}", status_code=204)
def remove_member(
    workspace_id: Id,
    user_id: Id,
    principal: Annotated[Principal, Depends(require_csrf)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> None:
    """Remove a member from a workspace."""
    service.remove_member(principal, workspace_id, user_id)


@router.get("/audit", response_model=Page[AuditEvent])
def list_audit_events(
    principal: Annotated[Principal, Depends(require_principal)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
    *,
    workspace_id: Id | None = None,
    action: str | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> Page[AuditEvent]:
    """Return a page of audit events."""
    return service.list_audit_events(
        principal,
        workspace_id=workspace_id,
        action=action,
        offset=offset,
        limit=limit,
    )


@router.get("/audit/verify", response_model=AuditVerifyResponse)
def verify_audit_chain(
    principal: Annotated[Principal, Depends(require_principal)],
    service: Annotated[IdentityService, Depends(get_identity_service)],
) -> AuditVerifyResponse:
    """Verify the integrity of the audit log hash chain."""
    return AuditVerifyResponse(valid=service.verify_audit_chain(principal))
