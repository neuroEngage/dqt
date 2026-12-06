"""API tests for /auth, /workspaces, and /audit routes."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from dq.contracts.enums import Role
from dq.contracts.models import Principal
from dq.identity.service import IdentityService


@pytest.mark.unit
def test_login_sets_secure_cookies_me_and_logout(
    client: TestClient,
    service: IdentityService,
) -> None:
    service.create_user(email="alice@example.com", password="StrongPassword!123", is_admin=True)

    resp = client.post(
        "/auth/login",
        json={"email": "alice@example.com", "password": "StrongPassword!123"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["principal"]["email"] == "alice@example.com"
    csrf = body["csrf_token"]

    set_cookie_headers = resp.headers.get_list("set-cookie")
    session_cookie_hdr = next(h for h in set_cookie_headers if h.startswith("dq_session="))
    assert "HttpOnly" in session_cookie_hdr
    assert "Secure" in session_cookie_hdr
    assert "samesite=lax" in session_cookie_hdr.lower()

    # /auth/me works with session cookie
    me_resp = client.get("/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.json()["email"] == "alice@example.com"

    # Unsafe POST /auth/logout without CSRF -> 403
    no_csrf = client.post("/auth/logout")
    assert no_csrf.status_code == 403

    # Wrong CSRF -> 403
    bad_csrf = client.post("/auth/logout", headers={"X-CSRF-Token": "wrong-token"})
    assert bad_csrf.status_code == 403

    # Valid CSRF -> 204 and session is revoked
    ok_logout = client.post("/auth/logout", headers={"X-CSRF-Token": csrf})
    assert ok_logout.status_code == 204
    assert client.get("/auth/me").status_code == 401


@pytest.mark.unit
def test_workspaces_members_switch_and_404_isolation(
    client: TestClient,
    service: IdentityService,
) -> None:
    admin = service.create_user(
        email="admin@example.com", password="StrongPassword!123", is_admin=True
    )
    admin_p = Principal(user_id=admin.user_id, email=admin.email, is_admin=True)
    ws_a = service.create_workspace(admin_p, name="Alpha")
    ws_b = service.create_workspace(admin_p, name="Beta")

    bob = service.create_user(email="bob@example.com", password="StrongPassword!123")
    service.set_member_roles(admin_p, ws_a.workspace_id, bob.user_id, [Role.ANALYST])

    # Login as Bob
    login_resp = client.post(
        "/auth/login",
        json={"email": "bob@example.com", "password": "StrongPassword!123"},
    )
    assert login_resp.status_code == 200
    csrf = login_resp.json()["csrf_token"]

    # Bob only sees Workspace Alpha
    ws_list = client.get("/workspaces")
    assert ws_list.status_code == 200
    assert [w["workspace_id"] for w in ws_list.json()] == [ws_a.workspace_id]

    # Accessing members or switching to Workspace Beta returns 404 (not 403)
    assert client.get(f"/workspaces/{ws_b.workspace_id}/members").status_code == 404
    assert (
        client.post(
            "/workspaces/switch",
            json={"workspace_id": ws_b.workspace_id},
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 404
    )

    # Bob is Analyst in Alpha -> cannot list members (403)
    assert client.get(f"/workspaces/{ws_a.workspace_id}/members").status_code == 403

    # Login as Admin -> can manage members, list & verify audit
    admin_login = client.post(
        "/auth/login",
        json={"email": "admin@example.com", "password": "StrongPassword!123"},
    )
    assert admin_login.status_code == 200
    admin_csrf = admin_login.json()["csrf_token"]

    members_resp = client.get(f"/workspaces/{ws_a.workspace_id}/members")
    assert members_resp.status_code == 200
    assert len(members_resp.json()) == 1

    add_resp = client.post(
        f"/workspaces/{ws_b.workspace_id}/members",
        json={"user_id": bob.user_id, "roles": ["viewer"]},
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert add_resp.status_code == 200
    assert add_resp.json()["roles"] == ["viewer"]

    del_resp = client.delete(
        f"/workspaces/{ws_b.workspace_id}/members/{bob.user_id}",
        headers={"X-CSRF-Token": admin_csrf},
    )
    assert del_resp.status_code == 204

    audit_resp = client.get("/audit")
    assert audit_resp.status_code == 200
    assert audit_resp.json()["total"] >= 1

    verify_resp = client.get("/audit/verify")
    assert verify_resp.status_code == 200
    assert verify_resp.json() == {"valid": True}
