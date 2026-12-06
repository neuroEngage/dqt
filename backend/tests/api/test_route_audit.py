"""Route audit tests (T8.6): every route requires auth except /health and /api/v1/auth/login."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from dq.api import create_app, require_csrf, require_principal
from dq.identity import api as identity_api
from dq.quality import api as quality_api
from dq.remediation import api as remediation_api

EXEMPT_PATHS = frozenset(
    {
        "/health",
        "/api/v1/auth/login",
        "/openapi.json",
        "/docs",
        "/docs/oauth2-redirect",
        "/redoc",
    }
)

KNOWN_AUTH_DEPS: tuple[Callable[..., Any], ...] = (
    require_principal,
    require_csrf,
    identity_api.require_principal,
    identity_api.require_csrf,
    quality_api.get_current_principal,
    remediation_api.get_current_principal,
)


def _iter_dependant_calls(dependant: Any) -> list[Callable[..., Any]]:
    calls: list[Callable[..., Any]] = []
    if dependant.call is not None:
        calls.append(dependant.call)
    for sub in dependant.dependencies:
        calls.extend(_iter_dependant_calls(sub))
    return calls


def test_every_route_requires_authentication_except_exempt() -> None:
    """Every non-exempt route must declare an authentication/permission dependency."""
    app = create_app(use_fakes=True)
    missing_auth: list[str] = []

    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        if route.path in EXEMPT_PATHS:
            continue
        calls = _iter_dependant_calls(route.dependant)
        has_auth = any(
            call in KNOWN_AUTH_DEPS or getattr(call, "__name__", "").startswith("require_")
            for call in calls
        )
        if not has_auth:
            missing_auth.append(f"{sorted(route.methods)} {route.path}")

    assert not missing_auth, f"Routes missing auth dependency: {missing_auth}"


def test_openapi_operation_ids_are_unique_and_stable() -> None:
    """OpenAPI schema must have unique, non-empty operationId for every operation."""
    app = create_app(use_fakes=True)
    schema = app.openapi()
    seen: dict[str, str] = {}

    for path, path_item in schema["paths"].items():
        for method, op in path_item.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete"}:
                continue
            op_id = op.get("operationId")
            assert op_id, f"Missing operationId for {method.upper()} {path}"
            assert op_id not in seen, f"Duplicate operationId {op_id}: {seen[op_id]} vs {path}"
            seen[op_id] = f"{method.upper()} {path}"


def test_unauthenticated_requests_rejected_across_protected_routes() -> None:
    """Spot-check every module's routes reject unauthenticated callers with 401."""
    app = create_app(use_fakes=True)
    client = TestClient(app)

    protected_probes = [
        ("GET", "/api/v1/auth/me"),
        ("GET", "/api/v1/workspaces"),
        ("GET", "/api/v1/sources/connections"),
        ("GET", "/api/v1/profiling/runs/run_1"),
        ("GET", "/api/v1/quality/rules?workspace_id=ws_1"),
        ("GET", "/api/v1/remediation/handlers"),
        ("GET", "/api/v1/insights/snapshots/ver_1"),
        ("GET", "/api/v1/jobs/job_1"),
    ]
    for method, url in protected_probes:
        resp = client.request(method, url)
        assert resp.status_code == 401, f"{method} {url} returned {resp.status_code}"
        body = resp.json()
        assert body["code"] == "UNAUTHENTICATED"
        assert "request_id" in body
