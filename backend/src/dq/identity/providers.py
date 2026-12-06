"""Identity providers: interface, LocalIdentityProvider (argon2id + sessions), and OIDC stub."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Protocol, runtime_checkable

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from pydantic import SecretStr

from dq.contracts.enums import ErrorCode, Role
from dq.contracts.models import DTO, AuditEvent, Id, Principal
from dq.contracts.ports import AuditLog, Clock
from dq.identity.adapters.repo import IdentityRepository
from dq.identity.domain.audit_chain import normalize_utc
from dq.identity.domain.password_policy import validate_password_policy
from dq.platform.errors import AppError, unauthenticated
from dq.platform.hashing import sha256_text
from dq.platform.ids import new_id


class AuthSession(DTO):
    """Issued session returned to the API layer on login (never persisted in plaintext)."""

    principal: Principal
    session_token: SecretStr
    csrf_token: SecretStr
    expires_at: datetime


@runtime_checkable
class IdentityProvider(Protocol):
    """Port for authentication and session management."""

    def authenticate(
        self,
        email: str,
        password: str,
        *,
        previous_token: str | None = None,
    ) -> AuthSession: ...

    def validate_session(self, token: str, *, csrf_token: str | None = None) -> Principal: ...

    def logout(self, token: str) -> None: ...

    def revoke_all(self, user_id: Id) -> int: ...


_PASSWORD_HASHER = PasswordHasher()
# Pre-computed argon2id hash used to equalize timing when an email is unknown.
_DUMMY_PASSWORD_HASH = _PASSWORD_HASHER.hash("dq-dummy-timing-equalization-password")


def _extract_secret(value: str | SecretStr) -> str:
    return value.get_secret_value() if isinstance(value, SecretStr) else value


class LocalIdentityProvider:
    """Local email/password authentication with argon2id and SHA-256 opaque sessions."""

    def __init__(
        self,
        repo: IdentityRepository,
        clock: Clock,
        *,
        audit_log: AuditLog | None = None,
        session_ttl: timedelta = timedelta(hours=8),
        max_failed_attempts: int = 5,
        lockout_duration: timedelta = timedelta(minutes=15),
    ) -> None:
        self._repo = repo
        self._clock = clock
        self._audit_log = audit_log
        self._session_ttl = session_ttl
        self._max_failed_attempts = max_failed_attempts
        self._lockout_duration = lockout_duration

    def hash_password(self, password: str | SecretStr) -> str:
        """Validate password policy and return an argon2id hash."""
        raw = _extract_secret(password)
        validate_password_policy(raw)
        return _PASSWORD_HASHER.hash(raw)

    def verify_password(self, password_hash: str, password: str | SecretStr) -> bool:
        """Verify ``password`` against an argon2id ``password_hash``."""
        raw = _extract_secret(password)
        try:
            return _PASSWORD_HASHER.verify(password_hash, raw)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    def authenticate(
        self,
        email: str,
        password: str | SecretStr,
        *,
        previous_token: str | None = None,
    ) -> AuthSession:
        """Authenticate by email/password, rotate any previous session, and issue a new session.

        Edge cases:
        - Unknown email and wrong password perform argon2id verification and raise the same
          ``UNAUTHENTICATED`` message ("Invalid email or password") to prevent user enumeration.
        - Exceeding ``max_failed_attempts`` triggers a temporary lockout for ``lockout_duration``.
        - Disabled users cannot log in.
        """
        raw_password = _extract_secret(password)
        now = normalize_utc(self._clock.now())
        user = self._repo.get_user_by_email(email)

        if user is None:
            # Equalize timing with a dummy argon2id verification.
            self.verify_password(_DUMMY_PASSWORD_HASH, raw_password)
            raise unauthenticated("Invalid email or password")

        if user.locked_until is not None and normalize_utc(user.locked_until) > now:
            raise AppError(
                ErrorCode.AUTH_FAILED,
                "Account temporarily locked due to too many failed login attempts",
            )

        if not self.verify_password(user.password_hash, raw_password):
            will_lock = (user.failed_login_attempts + 1) >= self._max_failed_attempts
            locked_until = now + self._lockout_duration if will_lock else None
            self._repo.record_login_failure(user.id, locked_until=locked_until)
            raise unauthenticated("Invalid email or password")

        if not user.is_active:
            raise unauthenticated("Account is disabled")

        # Reset failure counters on successful authentication.
        if user.failed_login_attempts > 0 or user.locked_until is not None:
            self._repo.reset_login_failures(user.id)

        # Rotate previous session if one was presented (session fixation protection).
        if previous_token:
            self._repo.revoke_session(sha256_text(previous_token), revoked_at=now)

        workspaces = self._repo.list_workspaces_for_user(user.id, is_admin=user.is_admin)
        default_ws_id = workspaces[0].id if workspaces else None
        roles: list[Role] = []
        if default_ws_id is not None:
            membership = self._repo.get_membership(user.id, default_ws_id)
            if membership is not None:
                roles = [Role(r) for r in membership.roles_json]

        session_token = secrets.token_urlsafe(32)  # 256-bit random
        csrf_token = secrets.token_urlsafe(32)
        expires_at = now + self._session_ttl

        self._repo.create_session(
            user_id=user.id,
            token_hash=sha256_text(session_token),
            csrf_token_hash=sha256_text(csrf_token),
            active_workspace_id=default_ws_id,
            expires_at=expires_at,
        )

        principal = Principal(
            user_id=user.id,
            email=user.email,
            workspace_id=default_ws_id,
            roles=roles,
            is_admin=user.is_admin,
        )
        return AuthSession(
            principal=principal,
            session_token=SecretStr(session_token),
            csrf_token=SecretStr(csrf_token),
            expires_at=expires_at,
        )

    def validate_session(self, token: str, *, csrf_token: str | None = None) -> Principal:
        """Validate an opaque session token and return the active ``Principal``.

        Rejects unknown, revoked, or expired sessions, as well as disabled users.
        If ``csrf_token`` is provided, verifies it against the session's stored CSRF hash.
        """
        if not token:
            raise unauthenticated("Missing session token")
        now = normalize_utc(self._clock.now())
        sess = self._repo.get_session_by_token_hash(sha256_text(token))
        if sess is None or sess.revoked_at is not None:
            raise unauthenticated("Invalid or revoked session")
        if normalize_utc(sess.expires_at) <= now:
            raise unauthenticated("Session has expired")

        if csrf_token is not None and not secrets.compare_digest(
            sha256_text(csrf_token), sess.csrf_token_hash
        ):
            raise AppError(ErrorCode.FORBIDDEN, "Invalid CSRF token")

        user = self._repo.get_user_by_id(sess.user_id)
        if user is None or not user.is_active:
            raise unauthenticated("Account is disabled")

        roles: list[Role] = []
        if sess.active_workspace_id is not None:
            membership = self._repo.get_membership(user.id, sess.active_workspace_id)
            if membership is not None:
                roles = [Role(r) for r in membership.roles_json]

        return Principal(
            user_id=user.id,
            email=user.email,
            workspace_id=sess.active_workspace_id,
            roles=roles,
            is_admin=user.is_admin,
        )

    def logout(self, token: str) -> None:
        """Revoke the session associated with ``token``."""
        if not token:
            return
        now = normalize_utc(self._clock.now())
        self._repo.revoke_session(sha256_text(token), revoked_at=now)

    def revoke_all(self, user_id: Id) -> int:
        """Revoke all active sessions for ``user_id``."""
        now = normalize_utc(self._clock.now())
        return self._repo.revoke_all_user_sessions(user_id, revoked_at=now)

    def new_audit_event(
        self,
        *,
        actor_id: Id | None,
        workspace_id: Id | None,
        action: str,
        target_type: str,
        target_id: Id | None = None,
    ) -> None:
        """Record an audit event if an audit log is configured."""
        if self._audit_log is None:
            return

        self._audit_log.record(
            AuditEvent(
                event_id=new_id(),
                at=normalize_utc(self._clock.now()),
                actor_id=actor_id,
                workspace_id=workspace_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
            )
        )


class OidcIdentityProvider:
    """OIDC IdentityProvider stub (not configured in this phase)."""

    def _not_configured(self) -> AppError:
        return AppError(
            ErrorCode.VALIDATION_ERROR,
            "OIDC identity provider is not configured",
            {"provider": "oidc"},
        )

    def authenticate(
        self,
        email: str,
        password: str,
        *,
        previous_token: str | None = None,
    ) -> AuthSession:
        """Raise not-configured AppError."""
        raise self._not_configured()

    def validate_session(self, token: str, *, csrf_token: str | None = None) -> Principal:
        """Raise not-configured AppError."""
        raise self._not_configured()

    def logout(self, token: str) -> None:
        """Raise not-configured AppError."""
        raise self._not_configured()

    def revoke_all(self, user_id: Id) -> int:
        """Raise not-configured AppError."""
        raise self._not_configured()
