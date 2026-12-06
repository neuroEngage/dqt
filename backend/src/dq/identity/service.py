"""Identity service: users, workspaces, memberships, workspace switching, and audit."""

from __future__ import annotations

import re

from pydantic import SecretStr

from dq.contracts.enums import Permission, Role
from dq.contracts.models import DTO, AuditEvent, Id, Page, Principal
from dq.contracts.ports import AuditLog, Authorizer, Clock
from dq.identity.adapters.repo import IdentityRepository, SqlAuditLog
from dq.identity.domain.audit_chain import normalize_utc
from dq.identity.providers import AuthSession, LocalIdentityProvider
from dq.platform.errors import conflict, not_found, validation_error
from dq.platform.hashing import sha256_text
from dq.platform.ids import new_id


class UserSummary(DTO):
    """Public user representation (never includes password_hash)."""

    user_id: Id
    email: str
    display_name: str
    is_admin: bool
    is_active: bool


class WorkspaceSummary(DTO):
    """Public workspace representation."""

    workspace_id: Id
    name: str
    slug: str


class MemberSummary(DTO):
    """Workspace membership representation."""

    user_id: Id
    email: str
    display_name: str
    workspace_id: Id
    roles: list[Role]


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "workspace"


class IdentityService:
    """Application service orchestrating users, workspaces, memberships, and sessions."""

    def __init__(
        self,
        repo: IdentityRepository,
        provider: LocalIdentityProvider,
        authorizer: Authorizer,
        audit_log: AuditLog,
        clock: Clock,
    ) -> None:
        self._repo = repo
        self._provider = provider
        self._authorizer = authorizer
        self._audit_log = audit_log
        self._clock = clock

    def _record_audit(
        self,
        *,
        actor_id: Id | None,
        workspace_id: Id | None,
        action: str,
        target_type: str,
        target_id: Id | None = None,
        detail: dict[str, object] | None = None,
    ) -> None:
        self._audit_log.record(
            AuditEvent(
                event_id=new_id(),
                at=normalize_utc(self._clock.now()),
                actor_id=actor_id,
                workspace_id=workspace_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail=detail or {},
            )
        )

    def _require_workspace_visible(self, actor: Principal, workspace_id: Id) -> WorkspaceSummary:
        ws = self._repo.get_workspace(workspace_id)
        if ws is None:
            raise not_found("workspace", workspace_id)
        if not actor.is_admin:
            membership = self._repo.get_membership(actor.user_id, workspace_id)
            if membership is None:
                raise not_found("workspace", workspace_id)
        return WorkspaceSummary(workspace_id=ws.id, name=ws.name, slug=ws.slug)

    # ------------------------------------------------------------------- auth
    def login(
        self,
        email: str,
        password: str | SecretStr,
        *,
        previous_token: str | None = None,
    ) -> AuthSession:
        """Authenticate a user and record a login audit event."""
        auth_session = self._provider.authenticate(email, password, previous_token=previous_token)
        self._record_audit(
            actor_id=auth_session.principal.user_id,
            workspace_id=auth_session.principal.workspace_id,
            action="auth.login",
            target_type="user",
            target_id=auth_session.principal.user_id,
        )
        return auth_session

    def logout(self, token: str, *, actor: Principal | None = None) -> None:
        """Revoke the current session and record a logout audit event."""
        self._provider.logout(token)
        if actor is not None:
            self._record_audit(
                actor_id=actor.user_id,
                workspace_id=actor.workspace_id,
                action="auth.logout",
                target_type="user",
                target_id=actor.user_id,
            )

    # ------------------------------------------------------------------ users
    def create_user(
        self,
        *,
        email: str,
        password: str | SecretStr,
        display_name: str = "",
        is_admin: bool = False,
        actor: Principal | None = None,
    ) -> UserSummary:
        """Create a new user (email normalized to lowercase and unique)."""
        if actor is not None:
            self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        normalized_email = email.strip().lower()
        if not normalized_email or "@" not in normalized_email:
            raise validation_error("Valid email address is required")
        if self._repo.get_user_by_email(normalized_email) is not None:
            raise conflict("Email address is already registered")
        password_hash = self._provider.hash_password(password)
        user = self._repo.create_user(
            email=normalized_email,
            password_hash=password_hash,
            display_name=display_name,
            is_admin=is_admin,
        )
        self._record_audit(
            actor_id=actor.user_id if actor else user.id,
            workspace_id=actor.workspace_id if actor else None,
            action="user.created",
            target_type="user",
            target_id=user.id,
            detail={"is_admin": user.is_admin},
        )
        return UserSummary(
            user_id=user.id,
            email=user.email,
            display_name=user.display_name,
            is_admin=user.is_admin,
            is_active=user.is_active,
        )

    def set_user_admin(
        self,
        actor: Principal,
        target_user_id: Id,
        *,
        is_admin: bool,
    ) -> UserSummary:
        """Grant or revoke global admin status, refusing to demote the last active admin."""
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        target = self._repo.get_user_by_id(target_user_id)
        if target is None:
            raise not_found("user", target_user_id)
        if (
            target.is_admin
            and not is_admin
            and target.is_active
            and self._repo.count_active_admins() <= 1
        ):
            raise conflict("Cannot demote the last active admin")
        updated = self._repo.update_user_admin(target_user_id, is_admin)
        if updated is None:
            raise not_found("user", target_user_id)
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=actor.workspace_id,
            action="user.admin_updated",
            target_type="user",
            target_id=target_user_id,
            detail={"is_admin": is_admin},
        )
        return UserSummary(
            user_id=updated.id,
            email=updated.email,
            display_name=updated.display_name,
            is_admin=updated.is_admin,
            is_active=updated.is_active,
        )

    def deactivate_user(self, actor: Principal, target_user_id: Id) -> UserSummary:
        """Disable a user and immediately revoke all their sessions.

        Refuses to disable the last active global admin.
        """
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        target = self._repo.get_user_by_id(target_user_id)
        if target is None:
            raise not_found("user", target_user_id)
        if target.is_admin and target.is_active and self._repo.count_active_admins() <= 1:
            raise conflict("Cannot disable the last active admin")
        updated = self._repo.update_user_active(target_user_id, False)
        if updated is None:
            raise not_found("user", target_user_id)
        self._provider.revoke_all(target_user_id)
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=actor.workspace_id,
            action="user.deactivated",
            target_type="user",
            target_id=target_user_id,
        )
        return UserSummary(
            user_id=updated.id,
            email=updated.email,
            display_name=updated.display_name,
            is_admin=updated.is_admin,
            is_active=updated.is_active,
        )

    # ------------------------------------------------------------- workspaces
    def create_workspace(
        self,
        actor: Principal,
        *,
        name: str,
        slug: str | None = None,
    ) -> WorkspaceSummary:
        """Create a workspace (requires ``Permission.MEMBER_MANAGE``)."""
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        clean_name = name.strip()
        if not clean_name:
            raise validation_error("Workspace name cannot be empty")
        clean_slug = _slugify(slug if slug is not None else clean_name)
        if self._repo.get_workspace_by_slug(clean_slug) is not None:
            raise conflict("Workspace slug already exists")
        ws = self._repo.create_workspace(name=clean_name, slug=clean_slug)
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=ws.id,
            action="workspace.created",
            target_type="workspace",
            target_id=ws.id,
            detail={"slug": ws.slug},
        )
        return WorkspaceSummary(workspace_id=ws.id, name=ws.name, slug=ws.slug)

    def list_workspaces(self, actor: Principal) -> list[WorkspaceSummary]:
        """List workspaces visible to ``actor``."""
        rows = self._repo.list_workspaces_for_user(actor.user_id, is_admin=actor.is_admin)
        return [WorkspaceSummary(workspace_id=w.id, name=w.name, slug=w.slug) for w in rows]

    def switch_workspace(
        self,
        actor: Principal,
        session_token: str,
        workspace_id: Id,
    ) -> Principal:
        """Switch the active workspace on ``session_token``; returns 404 if inaccessible."""
        self._require_workspace_visible(actor, workspace_id)
        self._repo.update_session_workspace(sha256_text(session_token), workspace_id)
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=workspace_id,
            action="workspace.switched",
            target_type="workspace",
            target_id=workspace_id,
        )
        return self._provider.validate_session(session_token)

    # ------------------------------------------------------------ memberships
    def list_members(self, actor: Principal, workspace_id: Id) -> list[MemberSummary]:
        """List members of ``workspace_id`` (404 if workspace is inaccessible)."""
        self._require_workspace_visible(actor, workspace_id)
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        rows = self._repo.list_members(workspace_id)
        return [
            MemberSummary(
                user_id=user.id,
                email=user.email,
                display_name=user.display_name,
                workspace_id=membership.workspace_id,
                roles=[Role(r) for r in membership.roles_json],
            )
            for membership, user in rows
        ]

    def set_member_roles(
        self,
        actor: Principal,
        workspace_id: Id,
        target_user_id: Id,
        roles: list[Role],
    ) -> MemberSummary:
        """Assign or update a user's roles in ``workspace_id``."""
        self._require_workspace_visible(actor, workspace_id)
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        target = self._repo.get_user_by_id(target_user_id)
        if target is None:
            raise not_found("user", target_user_id)
        if not roles:
            raise validation_error("At least one role must be assigned")
        membership = self._repo.upsert_membership(
            user_id=target_user_id,
            workspace_id=workspace_id,
            roles=roles,
        )
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=workspace_id,
            action="member.updated",
            target_type="user",
            target_id=target_user_id,
            detail={"roles": [r.value for r in roles]},
        )
        return MemberSummary(
            user_id=target.id,
            email=target.email,
            display_name=target.display_name,
            workspace_id=membership.workspace_id,
            roles=[Role(r) for r in membership.roles_json],
        )

    def remove_member(
        self,
        actor: Principal,
        workspace_id: Id,
        target_user_id: Id,
    ) -> None:
        """Remove a user from ``workspace_id``."""
        self._require_workspace_visible(actor, workspace_id)
        self._authorizer.require(actor, Permission.MEMBER_MANAGE)
        target = self._repo.get_user_by_id(target_user_id)
        if target is None:
            raise not_found("user", target_user_id)
        if (
            target.is_admin
            and target.is_active
            and self._repo.count_active_admins() <= 1
            and target_user_id == actor.user_id
        ):
            raise conflict("Cannot remove the last active admin")
        removed = self._repo.remove_membership(target_user_id, workspace_id)
        if not removed:
            raise not_found("membership", target_user_id)
        self._record_audit(
            actor_id=actor.user_id,
            workspace_id=workspace_id,
            action="member.removed",
            target_type="user",
            target_id=target_user_id,
        )

    # ------------------------------------------------------------------ audit
    def list_audit_events(
        self,
        actor: Principal,
        *,
        workspace_id: Id | None = None,
        action: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Page[AuditEvent]:
        """List audit events (requires ``Permission.AUDIT_READ``)."""
        if workspace_id is not None:
            self._require_workspace_visible(actor, workspace_id)
        self._authorizer.require(actor, Permission.AUDIT_READ)
        if not isinstance(self._audit_log, SqlAuditLog):
            raise validation_error("Audit log listing is only supported with SqlAuditLog")
        return self._audit_log.list_events(
            workspace_id=workspace_id,
            action=action,
            offset=offset,
            limit=limit,
        )

    def verify_audit_chain(self, actor: Principal) -> bool:
        """Verify the audit log hash chain (requires ``Permission.AUDIT_READ``)."""
        self._authorizer.require(actor, Permission.AUDIT_READ)
        return self._audit_log.verify_chain()
