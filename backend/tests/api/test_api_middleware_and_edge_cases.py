"""Tests for dq.api middleware, auth, CSRF, rate limiting, and edge cases."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi import Depends
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dq.api import (
    CSRF_HEADER_NAME,
    SESSION_COOKIE_NAME,
    SlidingWindowRateLimiter,
    create_app,
    require,
    resolve_workspace,
)
from dq.api.middleware import BodySizeLimitMiddleware
from dq.contracts.enums import Permission, Role
from dq.contracts.models import Principal
from dq.identity import IdentityRepository
from dq.platform.config import Settings
from dq.platform.errors import AppError


def _make_settings(tmp_path: Path | None = None, *, max_upload_mb: int = 10) -> Settings:
    data_dir = tmp_path / "dq_data" if tmp_path else Path("./.dq_data")
    return Settings(
        metadata_db_url=SecretStr("sqlite:///:memory:"),
        secret_keys=SecretStr(Fernet.generate_key().decode("ascii")),
        max_upload_mb=max_upload_mb,
        cors_origins=["http://localhost:5173"],
        data_dir=data_dir,
    )


def _seed_user(
    app: Any,
    *,
    email: str,
    password: str,
    is_admin: bool = False,
    roles: list[Role] | None = None,
) -> tuple[str, str]:
    container = app.state.container
    repo = IdentityRepository(container.session_factory)
    pw_hash = container.identity_provider.hash_password(password)
    user = repo.create_user(email=email, password_hash=pw_hash, is_admin=is_admin)
    ws = repo.create_workspace(name=f"WS-{email}", slug=f"ws-{user.id}")
    repo.upsert_membership(user_id=user.id, workspace_id=ws.id, roles=roles or [Role.VIEWER])
    return user.id, ws.id


def _login(client: TestClient, email: str, password: str) -> tuple[str, str, str]:
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200, resp.text
    csrf_token = resp.json()["csrf_token"]
    session_cookie = client.cookies.get(SESSION_COOKIE_NAME)
    assert session_cookie
    return session_cookie, csrf_token, resp.json()["principal"]["workspace_id"]


def test_health_security_headers_and_request_id_echo() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    client = TestClient(app)

    resp = client.get("/health", headers={"X-Request-ID": "req-custom-123"})
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
    assert resp.headers["X-Request-ID"] == "req-custom-123"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"

    # Auto-generated request id when absent or invalid
    resp2 = client.get("/health", headers={"X-Request-ID": "bad id with spaces\n"})
    assert resp2.status_code == 200
    assert resp2.headers["X-Request-ID"]
    assert " " not in resp2.headers["X-Request-ID"]


def test_head_and_options_requests() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    client = TestClient(app)

    head_resp = client.head("/health")
    assert head_resp.status_code == 200
    assert head_resp.headers["X-Content-Type-Options"] == "nosniff"

    opt_resp = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert opt_resp.status_code == 200
    assert opt_resp.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert opt_resp.headers["access-control-allow-credentials"] == "true"


def test_cors_unknown_origin_not_echoed() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    client = TestClient(app)

    resp = client.get("/health", headers={"Origin": "https://evil.example.com"})
    assert resp.status_code == 200
    assert "access-control-allow-origin" not in resp.headers

    preflight = client.options(
        "/api/v1/auth/login",
        headers={
            "Origin": "https://evil.example.com",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_malformed_json_and_wrong_content_type_return_error_envelope() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    client = TestClient(app)

    malformed = client.post(
        "/api/v1/auth/login",
        content=b"{not-valid-json",
        headers={"Content-Type": "application/json", "X-Request-ID": "req-malformed"},
    )
    assert malformed.status_code == 422
    body = malformed.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert body["request_id"] == "req-malformed"
    assert "details" in body
    assert "Traceback" not in malformed.text

    wrong_ct = client.post(
        "/api/v1/auth/login",
        content=b"email=a@b.com&password=longpassword123",
        headers={"Content-Type": "text/plain", "X-Request-ID": "req-wrong-ct"},
    )
    assert wrong_ct.status_code == 422
    body2 = wrong_ct.json()
    assert body2["code"] == "VALIDATION_ERROR"
    assert body2["request_id"] == "req-wrong-ct"
    assert "Traceback" not in wrong_ct.text


def test_oversized_content_length_rejected_before_buffering() -> None:
    called = False
    receive_called = False

    async def dummy_app(scope: Any, receive: Any, send: Any) -> None:
        nonlocal called
        called = True

    middleware = BodySizeLimitMiddleware(dummy_app, max_body_bytes=100)
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal receive_called
        receive_called = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg: dict[str, Any]) -> None:
        sent.append(msg)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/sources/uploads",
        "headers": [(b"content-length", b"1000")],
        "state": {"request_id": "req-oversize"},
    }
    asyncio.run(middleware(scope, receive, send))

    assert not called
    assert not receive_called
    assert sent[0]["status"] == 413
    assert b'"FILE_TOO_LARGE"' in sent[1]["body"]
    assert b'"req-oversize"' in sent[1]["body"]


def test_invalid_content_length_rejected() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    client = TestClient(app)

    resp = client.post(
        "/api/v1/auth/login",
        content=b"{}",
        headers={"Content-Length": "-5", "Content-Type": "application/json"},
    )
    assert resp.status_code == 422
    assert resp.json()["code"] == "VALIDATION_ERROR"


def test_huge_limit_rejected_and_unicode_paths_and_trailing_slashes() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    _seed_user(
        app,
        email="admin@example.com",
        password="CorrectHorseBattery99!",
        is_admin=True,
        roles=[Role.ADMIN],
    )
    client = TestClient(app, base_url="https://testserver")
    _, csrf_token, _ = _login(client, "admin@example.com", "CorrectHorseBattery99!")

    # Huge limit (> 200) rejected
    huge = client.get("/api/v1/sources/connections?limit=500")
    assert huge.status_code == 422
    assert huge.json()["code"] == "VALIDATION_ERROR"

    # Unicode in path returns clean JSON 404 error envelope
    unicode_resp = client.get(
        "/api/v1/profiling/runs/run_missing/columns/na%C3%AFve_%E6%97%A5%E6%9C%AC%E8%AA%9E",
        headers={"X-Request-ID": "req-unicode"},
    )
    assert unicode_resp.status_code == 404
    assert unicode_resp.json()["code"] == "NOT_FOUND"
    assert unicode_resp.json()["request_id"] == "req-unicode"

    # Trailing slashes redirect cleanly
    slash_resp = client.get("/health/", follow_redirects=True)
    assert slash_resp.status_code == 200
    assert slash_resp.json() == {"status": "ok"}

    me_slash = client.get("/api/v1/auth/me/", follow_redirects=True)
    assert me_slash.status_code == 200
    assert me_slash.json()["workspace_id"]
    assert csrf_token


def test_csrf_and_expired_session_mid_request() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)
    user_id, _ = _seed_user(
        app,
        email="steward@example.com",
        password="CorrectHorseBattery99!",
        roles=[Role.DATA_STEWARD],
    )
    client = TestClient(app, base_url="https://testserver")
    _, csrf_token, _ = _login(client, "steward@example.com", "CorrectHorseBattery99!")

    # Unsafe POST without CSRF header -> 403
    no_csrf = client.post("/api/v1/workspaces", json={"name": "New WS"})
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "FORBIDDEN"

    # Unsafe POST with mismatched CSRF header -> 403
    bad_csrf = client.post(
        "/api/v1/workspaces",
        json={"name": "New WS"},
        headers={CSRF_HEADER_NAME: "wrong-token"},
    )
    assert bad_csrf.status_code == 403
    assert bad_csrf.json()["code"] == "FORBIDDEN"

    # Expire/revoke session mid-request -> 401
    repo = IdentityRepository(app.state.container.session_factory)
    repo.revoke_all_user_sessions(user_id, revoked_at=app.state.container.clock.now())

    expired = client.get("/api/v1/auth/me")
    assert expired.status_code == 401
    assert expired.json()["code"] == "UNAUTHENTICATED"

    expired_post = client.post(
        "/api/v1/auth/logout",
        headers={CSRF_HEADER_NAME: csrf_token},
    )
    assert expired_post.status_code == 401
    assert expired_post.json()["code"] == "UNAUTHENTICATED"


def test_unhandled_exception_never_leaks_stack_trace() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)

    @app.get("/api/v1/test-boom", dependencies=[Depends(require(Permission.DATASET_READ))])
    def boom() -> dict[str, str]:
        raise RuntimeError("secret internal failure: postgres://user:pass@host/db")

    _seed_user(
        app,
        email="viewer@example.com",
        password="CorrectHorseBattery99!",
        roles=[Role.VIEWER],
    )
    client = TestClient(app, base_url="https://testserver", raise_server_exceptions=False)
    _login(client, "viewer@example.com", "CorrectHorseBattery99!")

    resp = client.get("/api/v1/test-boom", headers={"X-Request-ID": "req-boom"})
    assert resp.status_code == 500
    body = resp.json()
    assert body == {
        "code": "INTERNAL",
        "message": "Internal server error",
        "details": {},
        "request_id": "req-boom",
    }
    assert "Traceback" not in resp.text
    assert "secret internal failure" not in resp.text


def test_rate_limiting_on_login_and_connection_test() -> None:
    limiter = SlidingWindowRateLimiter(login_limit=2, connection_test_limit=2, window_seconds=60)
    app = create_app(settings=_make_settings(), use_fakes=True, rate_limiter=limiter)
    client = TestClient(app)

    for _ in range(2):
        r = client.post(
            "/api/v1/auth/login",
            json={"email": "nobody@example.com", "password": "wrongpassword123"},
        )
        assert r.status_code == 401

    limited = client.post(
        "/api/v1/auth/login",
        json={"email": "nobody@example.com", "password": "wrongpassword123"},
        headers={"X-Request-ID": "req-rl"},
    )
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    assert limited.json()["code"] == "CONFLICT"
    assert limited.json()["request_id"] == "req-rl"

    # Connection test rate limit
    for _ in range(2):
        r = client.post("/api/v1/sources/connections/conn_1/test")
        assert r.status_code == 401
    conn_limited = client.post("/api/v1/sources/connections/conn_1/test")
    assert conn_limited.status_code == 429


def test_require_permission_and_resolve_workspace() -> None:
    app = create_app(settings=_make_settings(), use_fakes=True)

    @app.get(
        "/api/v1/test-perm",
        dependencies=[Depends(require(Permission.CONNECTION_MANAGE))],
    )
    def protected_route() -> dict[str, bool]:
        return {"ok": True}

    _seed_user(
        app,
        email="viewer2@example.com",
        password="CorrectHorseBattery99!",
        roles=[Role.VIEWER],
    )
    client = TestClient(app, base_url="https://testserver")
    _, _, ws_id = _login(client, "viewer2@example.com", "CorrectHorseBattery99!")

    denied = client.get("/api/v1/test-perm")
    assert denied.status_code == 403
    assert denied.json()["code"] == "FORBIDDEN"

    principal = Principal(
        user_id="u1",
        email="u1@example.com",
        workspace_id=ws_id,
        roles=[Role.VIEWER],
    )
    assert resolve_workspace(principal) == ws_id
    assert resolve_workspace(principal, ws_id) == ws_id

    with pytest.raises(AppError) as exc_info:
        resolve_workspace(principal, "foreign-ws")
    assert exc_info.value.http_status == 404

    no_ws = Principal(user_id="u2", email="u2@example.com", workspace_id=None, roles=[])
    with pytest.raises(AppError) as exc_info2:
        resolve_workspace(no_ws)
    assert exc_info2.value.http_status == 404


def test_create_app_real_mode_with_sqlite_settings(tmp_path: Path) -> None:
    settings = _make_settings(tmp_path)
    app = create_app(settings=settings, use_fakes=False)
    client = TestClient(app)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}
