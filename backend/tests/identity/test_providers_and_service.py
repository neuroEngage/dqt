"""Tests for LocalIdentityProvider, OidcIdentityProvider, and IdentityService."""

from __future__ import annotations

import time

import pytest

from dq.contracts.enums import ErrorCode, Permission, Role
from dq.contracts.models import Principal
from dq.identity.adapters.repo import IdentityRepository
from dq.identity.authorizer import DefaultAuthorizer
from dq.identity.providers import (
    IdentityProvider,
    LocalIdentityProvider,
    OidcIdentityProvider,
)
from dq.identity.service import IdentityService
from dq.platform.clock import FixedClock
from dq.platform.errors import AppError
from dq.platform.hashing import sha256_text


@pytest.mark.unit
def test_password_policy_rejects_short_blank_and_common(
    provider: LocalIdentityProvider,
) -> None:
    for bad in [
        "short123",
        "           ",
        " " * 12,
        "password1234",
        "Password1234",
        "123456789012",
    ]:
        with pytest.raises(AppError) as exc:
            provider.hash_password(bad)
        assert exc.value.code == ErrorCode.VALIDATION_ERROR
        assert bad.strip() not in exc.value.message or bad.strip() == ""

    hashed = provider.hash_password("correct-horse-battery-staple!")
    assert hashed.startswith("$argon2id$")
    assert provider.verify_password(hashed, "correct-horse-battery-staple!") is True
    assert provider.verify_password(hashed, "wrong-password-12345") is False


@pytest.mark.unit
def test_email_case_insensitive_and_unique(service: IdentityService) -> None:
    u1 = service.create_user(
        email="Alice@Example.COM ",
        password="StrongPassword!123",
        display_name="Alice",
    )
    assert u1.email == "alice@example.com"

    with pytest.raises(AppError) as exc:
        service.create_user(email="alice@example.com", password="StrongPassword!123")
    assert exc.value.code == ErrorCode.CONFLICT


@pytest.mark.unit
def test_wrong_password_and_unknown_user_same_message_and_similar_timing(
    service: IdentityService,
    provider: LocalIdentityProvider,
) -> None:
    service.create_user(email="alice@example.com", password="StrongPassword!123")

    t0 = time.perf_counter()
    with pytest.raises(AppError) as exc_wrong:
        provider.authenticate("alice@example.com", "WrongPassword!999")
    dt_wrong = time.perf_counter() - t0

    t1 = time.perf_counter()
    with pytest.raises(AppError) as exc_unknown:
        provider.authenticate("nobody@example.com", "WrongPassword!999")
    dt_unknown = time.perf_counter() - t1

    assert exc_wrong.value.code == exc_unknown.value.code == ErrorCode.UNAUTHENTICATED
    assert exc_wrong.value.message == exc_unknown.value.message == "Invalid email or password"
    # Both executed argon2id verification, so timing should be within a generous 10x factor
    assert max(dt_wrong, dt_unknown) < 10 * max(min(dt_wrong, dt_unknown), 1e-4)


@pytest.mark.unit
def test_login_throttling_and_temporary_lockout(
    service: IdentityService,
    provider: LocalIdentityProvider,
    clock: FixedClock,
) -> None:
    service.create_user(email="bob@example.com", password="StrongPassword!123")

    # 3 failed attempts trigger lockout (max_failed_attempts=3 in fixture)
    for _ in range(3):
        with pytest.raises(AppError) as exc:
            provider.authenticate("bob@example.com", "WrongPassword!999")
        assert exc.value.code == ErrorCode.UNAUTHENTICATED

    # Even correct password is rejected while locked
    with pytest.raises(AppError) as locked_exc:
        provider.authenticate("bob@example.com", "StrongPassword!123")
    assert locked_exc.value.code == ErrorCode.AUTH_FAILED

    # After lockout duration elapses, login succeeds
    clock.advance(minutes=11)
    session = provider.authenticate("bob@example.com", "StrongPassword!123")
    assert session.principal.email == "bob@example.com"


@pytest.mark.unit
def test_session_token_hashed_and_expiry_revocation_rotation(
    service: IdentityService,
    provider: LocalIdentityProvider,
    repo: IdentityRepository,
    clock: FixedClock,
) -> None:
    user = service.create_user(email="carol@example.com", password="StrongPassword!123")
    s1 = provider.authenticate("carol@example.com", "StrongPassword!123")
    raw_token1 = s1.session_token.get_secret_value()

    # Plaintext token is not stored; only SHA-256 is stored
    stored = repo.get_session_by_token_hash(sha256_text(raw_token1))
    assert stored is not None
    assert stored.token_hash != raw_token1
    assert len(stored.token_hash) == 64

    # Valid now
    assert provider.validate_session(raw_token1).user_id == user.user_id

    # Rotation on login invalidates previous_token
    s2 = provider.authenticate("carol@example.com", "StrongPassword!123", previous_token=raw_token1)
    raw_token2 = s2.session_token.get_secret_value()
    with pytest.raises(AppError) as exc_rot:
        provider.validate_session(raw_token1)
    assert exc_rot.value.code == ErrorCode.UNAUTHENTICATED

    # Expiry rejects session
    clock.advance(hours=3)
    with pytest.raises(AppError) as exc_exp:
        provider.validate_session(raw_token2)
    assert exc_exp.value.code == ErrorCode.UNAUTHENTICATED

    # Logout / revoke_all rejects session
    s3 = provider.authenticate("carol@example.com", "StrongPassword!123")
    raw_token3 = s3.session_token.get_secret_value()
    provider.logout(raw_token3)
    with pytest.raises(AppError):
        provider.validate_session(raw_token3)

    s4 = provider.authenticate("carol@example.com", "StrongPassword!123")
    assert provider.revoke_all(user.user_id) >= 1
    with pytest.raises(AppError):
        provider.validate_session(s4.session_token.get_secret_value())


@pytest.mark.unit
def test_disabled_user_sessions_die_immediately(
    service: IdentityService,
    provider: LocalIdentityProvider,
) -> None:
    admin = service.create_user(
        email="admin@example.com", password="StrongPassword!123", is_admin=True
    )
    user = service.create_user(email="dave@example.com", password="StrongPassword!123")
    sess = provider.authenticate("dave@example.com", "StrongPassword!123")
    token = sess.session_token.get_secret_value()
    assert provider.validate_session(token).user_id == user.user_id

    admin_principal = Principal(user_id=admin.user_id, email=admin.email, is_admin=True)
    service.deactivate_user(admin_principal, user.user_id)

    with pytest.raises(AppError) as exc:
        provider.validate_session(token)
    assert exc.value.code == ErrorCode.UNAUTHENTICATED


@pytest.mark.unit
def test_last_admin_cannot_be_demoted_or_disabled(service: IdentityService) -> None:
    admin = service.create_user(
        email="root@example.com", password="StrongPassword!123", is_admin=True
    )
    admin_p = Principal(user_id=admin.user_id, email=admin.email, is_admin=True)

    with pytest.raises(AppError) as exc_demote:
        service.set_user_admin(admin_p, admin.user_id, is_admin=False)
    assert exc_demote.value.code == ErrorCode.CONFLICT

    with pytest.raises(AppError) as exc_disable:
        service.deactivate_user(admin_p, admin.user_id)
    assert exc_disable.value.code == ErrorCode.CONFLICT

    # Adding a second admin allows demoting the first
    second = service.create_user(
        email="root2@example.com", password="StrongPassword!123", is_admin=True, actor=admin_p
    )
    demoted = service.set_user_admin(admin_p, admin.user_id, is_admin=False)
    assert demoted.is_admin is False
    assert second.is_admin is True


@pytest.mark.unit
def test_role_in_workspace_a_grants_nothing_in_b(
    service: IdentityService,
    provider: LocalIdentityProvider,
    authorizer: DefaultAuthorizer,
) -> None:
    admin = service.create_user(
        email="admin@example.com", password="StrongPassword!123", is_admin=True
    )
    admin_p = Principal(user_id=admin.user_id, email=admin.email, is_admin=True)
    ws_a = service.create_workspace(admin_p, name="Workspace A")
    ws_b = service.create_workspace(admin_p, name="Workspace B")

    user = service.create_user(email="eve@example.com", password="StrongPassword!123")
    service.set_member_roles(admin_p, ws_a.workspace_id, user.user_id, [Role.DATA_STEWARD])

    sess = provider.authenticate("eve@example.com", "StrongPassword!123")
    token = sess.session_token.get_secret_value()
    assert sess.principal.workspace_id == ws_a.workspace_id
    authorizer.require(sess.principal, Permission.FIX_APPROVE)

    # User is not in Workspace B -> switching returns 404 NOT_FOUND
    with pytest.raises(AppError) as exc_switch:
        service.switch_workspace(sess.principal, token, ws_b.workspace_id)
    assert exc_switch.value.code == ErrorCode.NOT_FOUND

    # Even if added as Viewer in Workspace B, Steward in A grants nothing in B
    service.set_member_roles(admin_p, ws_b.workspace_id, user.user_id, [Role.VIEWER])
    switched = service.switch_workspace(sess.principal, token, ws_b.workspace_id)
    assert switched.workspace_id == ws_b.workspace_id
    assert switched.roles == [Role.VIEWER]
    with pytest.raises(AppError) as exc_perm:
        authorizer.require(switched, Permission.FIX_APPROVE)
    assert exc_perm.value.code == ErrorCode.FORBIDDEN


@pytest.mark.unit
def test_oidc_provider_stub_raises_not_configured() -> None:
    oidc = OidcIdentityProvider()
    assert isinstance(oidc, IdentityProvider)
    for fn in [
        lambda: oidc.authenticate("a@b.com", "password12345"),
        lambda: oidc.validate_session("tok"),
        lambda: oidc.logout("tok"),
        lambda: oidc.revoke_all("u1"),
    ]:
        with pytest.raises(AppError) as exc:
            fn()
        assert "not configured" in exc.value.message.lower()
