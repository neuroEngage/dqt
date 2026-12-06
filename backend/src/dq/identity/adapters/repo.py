"""SQLAlchemy repositories for identity, sessions, workspaces, memberships, and audit."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any, cast

from pydantic import SecretStr
from sqlalchemy import CursorResult, func, select, update
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.enums import Role
from dq.contracts.models import AuditEvent, Id, Page
from dq.identity.domain.audit_chain import compute_audit_hash, normalize_utc
from dq.identity.models import (
    AuditEventORM,
    MembershipORM,
    SessionORM,
    UserORM,
    WorkspaceORM,
)
from dq.platform.db import session_scope
from dq.platform.ids import new_id
from dq.platform.logging import REDACTED

_AUDIT_SECRET_KEYS = frozenset(
    {
        "password",
        "passwd",
        "password_hash",
        "secret",
        "secret_key",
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
    }
)


def sanitize_audit_detail(detail: dict[str, Any]) -> dict[str, Any]:
    """Recursively redact secret keys and SecretStr values from audit event details."""
    sanitized: dict[str, Any] = {}
    for key, value in detail.items():
        if key.lower() in _AUDIT_SECRET_KEYS or isinstance(value, SecretStr):
            sanitized[key] = REDACTED
        elif isinstance(value, dict):
            sanitized[key] = sanitize_audit_detail(value)
        elif isinstance(value, list):
            sanitized[key] = [
                sanitize_audit_detail(item)
                if isinstance(item, dict)
                else (REDACTED if isinstance(item, SecretStr) else item)
                for item in value
            ]
        else:
            sanitized[key] = value
    return sanitized


def _orm_to_audit_event(row: AuditEventORM) -> AuditEvent:
    return AuditEvent(
        event_id=row.event_id,
        at=normalize_utc(row.at),
        actor_id=row.actor_id,
        workspace_id=row.workspace_id,
        action=row.action,
        target_type=row.target_type,
        target_id=row.target_id,
        detail=dict(row.detail_json),
        prev_hash=row.prev_hash,
        hash=row.hash,
    )


class IdentityRepository:
    """SQL persistence for users, workspaces, memberships, and sessions."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    # ------------------------------------------------------------------ users
    def create_user(
        self,
        *,
        email: str,
        password_hash: str,
        display_name: str = "",
        is_admin: bool = False,
        is_active: bool = True,
        user_id: Id | None = None,
    ) -> UserORM:
        normalized_email = email.strip().lower()
        with session_scope(self._factory) as db:
            user = UserORM(
                id=user_id or new_id(),
                email=normalized_email,
                display_name=display_name.strip(),
                password_hash=password_hash,
                is_admin=is_admin,
                is_active=is_active,
            )
            db.add(user)
            db.flush()
            db.refresh(user)
            return user

    def get_user_by_id(self, user_id: Id) -> UserORM | None:
        with session_scope(self._factory) as db:
            return db.get(UserORM, user_id)

    def get_user_by_email(self, email: str) -> UserORM | None:
        normalized = email.strip().lower()
        with session_scope(self._factory) as db:
            stmt = select(UserORM).where(UserORM.email == normalized)
            return db.scalars(stmt).first()

    def count_active_admins(self) -> int:
        with session_scope(self._factory) as db:
            stmt = select(func.count(UserORM.id)).where(
                UserORM.is_admin.is_(True),
                UserORM.is_active.is_(True),
            )
            return int(db.scalar(stmt) or 0)

    def update_user_admin(self, user_id: Id, is_admin: bool) -> UserORM | None:
        with session_scope(self._factory) as db:
            user = db.get(UserORM, user_id)
            if user is None:
                return None
            user.is_admin = is_admin
            db.flush()
            db.refresh(user)
            return user

    def update_user_active(self, user_id: Id, is_active: bool) -> UserORM | None:
        with session_scope(self._factory) as db:
            user = db.get(UserORM, user_id)
            if user is None:
                return None
            user.is_active = is_active
            db.flush()
            db.refresh(user)
            return user

    def record_login_failure(
        self,
        user_id: Id,
        *,
        locked_until: datetime | None,
    ) -> UserORM | None:
        with session_scope(self._factory) as db:
            user = db.get(UserORM, user_id)
            if user is None:
                return None
            user.failed_login_attempts += 1
            if locked_until is not None:
                user.locked_until = locked_until
            db.flush()
            db.refresh(user)
            return user

    def reset_login_failures(self, user_id: Id) -> None:
        with session_scope(self._factory) as db:
            db.execute(
                update(UserORM)
                .where(UserORM.id == user_id)
                .values(failed_login_attempts=0, locked_until=None)
            )

    # ------------------------------------------------------------- workspaces
    def create_workspace(
        self,
        *,
        name: str,
        slug: str,
        workspace_id: Id | None = None,
    ) -> WorkspaceORM:
        with session_scope(self._factory) as db:
            ws = WorkspaceORM(
                id=workspace_id or new_id(),
                name=name.strip(),
                slug=slug.strip().lower(),
            )
            db.add(ws)
            db.flush()
            db.refresh(ws)
            return ws

    def get_workspace(self, workspace_id: Id) -> WorkspaceORM | None:
        with session_scope(self._factory) as db:
            return db.get(WorkspaceORM, workspace_id)

    def get_workspace_by_slug(self, slug: str) -> WorkspaceORM | None:
        with session_scope(self._factory) as db:
            stmt = select(WorkspaceORM).where(WorkspaceORM.slug == slug.strip().lower())
            return db.scalars(stmt).first()

    def list_workspaces_for_user(self, user_id: Id, *, is_admin: bool) -> list[WorkspaceORM]:
        with session_scope(self._factory) as db:
            if is_admin:
                stmt = select(WorkspaceORM).order_by(WorkspaceORM.name.asc())
                return list(db.scalars(stmt).all())
            stmt = (
                select(WorkspaceORM)
                .join(MembershipORM, MembershipORM.workspace_id == WorkspaceORM.id)
                .where(MembershipORM.user_id == user_id)
                .order_by(WorkspaceORM.name.asc())
            )
            return list(db.scalars(stmt).all())

    # ------------------------------------------------------------ memberships
    def upsert_membership(
        self,
        *,
        user_id: Id,
        workspace_id: Id,
        roles: list[Role],
    ) -> MembershipORM:
        role_values = sorted({r.value for r in roles})
        with session_scope(self._factory) as db:
            stmt = select(MembershipORM).where(
                MembershipORM.user_id == user_id,
                MembershipORM.workspace_id == workspace_id,
            )
            existing = db.scalars(stmt).first()
            if existing is not None:
                existing.roles_json = role_values
                db.flush()
                db.refresh(existing)
                return existing
            membership = MembershipORM(
                id=new_id(),
                user_id=user_id,
                workspace_id=workspace_id,
                roles_json=role_values,
            )
            db.add(membership)
            db.flush()
            db.refresh(membership)
            return membership

    def get_membership(self, user_id: Id, workspace_id: Id) -> MembershipORM | None:
        with session_scope(self._factory) as db:
            stmt = select(MembershipORM).where(
                MembershipORM.user_id == user_id,
                MembershipORM.workspace_id == workspace_id,
            )
            return db.scalars(stmt).first()

    def list_members(self, workspace_id: Id) -> list[tuple[MembershipORM, UserORM]]:
        with session_scope(self._factory) as db:
            stmt = (
                select(MembershipORM, UserORM)
                .join(UserORM, UserORM.id == MembershipORM.user_id)
                .where(MembershipORM.workspace_id == workspace_id)
                .order_by(UserORM.email.asc())
            )
            return [(m, u) for m, u in db.execute(stmt).all()]

    def remove_membership(self, user_id: Id, workspace_id: Id) -> bool:
        with session_scope(self._factory) as db:
            stmt = select(MembershipORM).where(
                MembershipORM.user_id == user_id,
                MembershipORM.workspace_id == workspace_id,
            )
            existing = db.scalars(stmt).first()
            if existing is None:
                return False
            db.delete(existing)
            return True

    # --------------------------------------------------------------- sessions
    def create_session(
        self,
        *,
        user_id: Id,
        token_hash: str,
        csrf_token_hash: str,
        active_workspace_id: Id | None,
        expires_at: datetime,
    ) -> SessionORM:
        with session_scope(self._factory) as db:
            sess = SessionORM(
                id=new_id(),
                user_id=user_id,
                token_hash=token_hash,
                csrf_token_hash=csrf_token_hash,
                active_workspace_id=active_workspace_id,
                expires_at=expires_at,
                revoked_at=None,
            )
            db.add(sess)
            db.flush()
            db.refresh(sess)
            return sess

    def get_session_by_token_hash(self, token_hash: str) -> SessionORM | None:
        with session_scope(self._factory) as db:
            stmt = select(SessionORM).where(SessionORM.token_hash == token_hash)
            return db.scalars(stmt).first()

    def update_session_workspace(self, token_hash: str, workspace_id: Id) -> SessionORM | None:
        with session_scope(self._factory) as db:
            stmt = select(SessionORM).where(SessionORM.token_hash == token_hash)
            sess = db.scalars(stmt).first()
            if sess is None:
                return None
            sess.active_workspace_id = workspace_id
            db.flush()
            db.refresh(sess)
            return sess

    def revoke_session(self, token_hash: str, *, revoked_at: datetime) -> bool:
        with session_scope(self._factory) as db:
            stmt = select(SessionORM).where(
                SessionORM.token_hash == token_hash,
                SessionORM.revoked_at.is_(None),
            )
            sess = db.scalars(stmt).first()
            if sess is None:
                return False
            sess.revoked_at = revoked_at
            return True

    def revoke_all_user_sessions(self, user_id: Id, *, revoked_at: datetime) -> int:
        with session_scope(self._factory) as db:
            result = db.execute(
                update(SessionORM)
                .where(SessionORM.user_id == user_id, SessionORM.revoked_at.is_(None))
                .values(revoked_at=revoked_at)
            )
            return int(cast(CursorResult[Any], result).rowcount or 0)


class SqlAuditLog:
    """Append-only, hash-chained SQL AuditLog implementation.

    No update or delete methods are exposed. Concurrent writes are serialized via a
    process lock and ``with_for_update()`` on the tail row so the chain stays linear.
    """

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory
        self._write_lock = threading.Lock()

    def record(self, event: AuditEvent) -> AuditEvent:
        """Append ``event`` to the hash chain and return the stored event."""
        sanitized_detail = sanitize_audit_detail(event.detail)
        normalized_at = normalize_utc(event.at)
        clean_event = event.model_copy(update={"at": normalized_at, "detail": sanitized_detail})

        with self._write_lock, session_scope(self._factory) as db:
            tail_stmt = select(AuditEventORM).order_by(AuditEventORM.seq.desc()).limit(1)
            if db.bind is not None and db.bind.dialect.name != "sqlite":
                tail_stmt = tail_stmt.with_for_update()
            tail = db.scalars(tail_stmt).first()
            prev_hash = tail.hash if tail is not None else None

            digest = compute_audit_hash(clean_event, prev_hash)
            row = AuditEventORM(
                event_id=clean_event.event_id,
                at=normalized_at,
                actor_id=clean_event.actor_id,
                workspace_id=clean_event.workspace_id,
                action=clean_event.action,
                target_type=clean_event.target_type,
                target_id=clean_event.target_id,
                detail_json=sanitized_detail,
                prev_hash=prev_hash,
                hash=digest,
            )
            db.add(row)
            db.flush()
            return clean_event.model_copy(update={"prev_hash": prev_hash, "hash": digest})

    def verify_chain(self) -> bool:
        """Verify the entire audit log hash chain from genesis to tip."""
        with session_scope(self._factory) as db:
            stmt = select(AuditEventORM).order_by(AuditEventORM.seq.asc())
            prev_hash: str | None = None
            for row in db.scalars(stmt):
                if row.prev_hash != prev_hash:
                    return False
                ev = _orm_to_audit_event(row)
                if row.hash != compute_audit_hash(ev, prev_hash):
                    return False
                prev_hash = row.hash
            return True

    def list_events(
        self,
        *,
        workspace_id: Id | None = None,
        action: str | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> Page[AuditEvent]:
        """Return a page of audit events ordered newest-first."""
        clamped_limit = max(1, min(limit, 200))
        clamped_offset = max(0, offset)
        with session_scope(self._factory) as db:
            filters = []
            if workspace_id is not None:
                filters.append(AuditEventORM.workspace_id == workspace_id)
            if action is not None:
                filters.append(AuditEventORM.action == action)

            count_stmt = select(func.count(AuditEventORM.seq)).where(*filters)
            total = int(db.scalar(count_stmt) or 0)

            rows_stmt = (
                select(AuditEventORM)
                .where(*filters)
                .order_by(AuditEventORM.seq.desc())
                .offset(clamped_offset)
                .limit(clamped_limit)
            )
            items = [_orm_to_audit_event(row) for row in db.scalars(rows_stmt).all()]
            return Page(items=items, total=total, offset=clamped_offset, limit=clamped_limit)
