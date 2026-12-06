"""Shared helpers for integration tests (T10.5, T10.6, T10.7)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dq.api import CSRF_HEADER_NAME, SESSION_COOKIE_NAME, create_app
from dq.contracts.enums import Role
from dq.identity import IdentityRepository
from dq.platform.config import Settings


def make_integration_settings(tmp_path: Path, *, max_upload_mb: int = 10) -> Settings:
    """Create isolated in-memory/temp-dir Settings for integration tests."""
    return Settings(
        metadata_db_url=SecretStr("sqlite:///:memory:"),
        secret_keys=SecretStr(Fernet.generate_key().decode("ascii")),
        max_upload_mb=max_upload_mb,
        cors_origins=["http://localhost:5173"],
        data_dir=tmp_path / "dq_data",
    )


def seed_workspace_user(
    app: Any,
    *,
    email: str,
    password: str,
    workspace_id: str | None = None,
    workspace_name: str | None = None,
    is_admin: bool = False,
    roles: list[Role] | None = None,
) -> tuple[str, str]:
    """Create a user (and optionally a workspace) and assign roles in that workspace."""
    container = app.state.container
    repo = IdentityRepository(container.session_factory)
    pw_hash = container.identity_provider.hash_password(password)
    user = repo.create_user(email=email, password_hash=pw_hash, is_admin=is_admin)
    if workspace_id is None:
        ws = repo.create_workspace(
            name=workspace_name or f"WS-{email}",
            slug=f"ws-{user.id}",
        )
        ws_id = ws.id
    else:
        ws_id = workspace_id
    repo.upsert_membership(
        user_id=user.id,
        workspace_id=ws_id,
        roles=roles or [Role.VIEWER],
    )
    return user.id, ws_id


def login_client(app: Any, email: str, password: str) -> tuple[TestClient, dict[str, str], str]:
    """Return an authenticated ``(TestClient, csrf_headers, workspace_id)`` tuple."""
    client = TestClient(app, base_url="https://testserver")
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
    )
    assert resp.status_code == 200, f"Login failed for {email}: {resp.status_code} {resp.text}"
    body = resp.json()
    csrf_token = body["csrf_token"]
    assert client.cookies.get(SESSION_COOKIE_NAME)
    headers = {CSRF_HEADER_NAME: csrf_token}
    ws_id = body["principal"]["workspace_id"]
    return client, headers, ws_id


def build_integration_app(tmp_path: Path) -> Any:
    """Create a fresh FastAPI app wired with fakes and isolated temp storage."""
    return create_app(settings=make_integration_settings(tmp_path), use_fakes=True)
