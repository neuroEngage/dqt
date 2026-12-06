"""Tenant isolation integration tests (T10.5).

Verifies that with two workspaces (A and B), a privileged user in Workspace B
cannot read or mutate any resource belonging to Workspace A across:
identity, sources, profiling, quality, remediation, insights, and jobs.
Foreign workspace resources must return 404 (not 403 or 200).
"""

from __future__ import annotations

from pathlib import Path

from tests.integration.conftest import (
    build_integration_app,
    login_client,
    seed_workspace_user,
)

from dq.contracts.enums import PredicateOp, Role
from dq.contracts.models import DatasetRef, Principal


def test_tenant_isolation_no_cross_reads_or_cross_writes(tmp_path: Path) -> None:  # noqa: PLR0915
    """Create resources in Workspace A and verify Workspace B gets 404 across all modules."""
    app = build_integration_app(tmp_path)
    full_roles = [
        Role.ADMIN,
        Role.SOURCE_MANAGER,
        Role.ANALYST,
        Role.DATA_STEWARD,
    ]

    user_a_id, ws_a = seed_workspace_user(
        app,
        email="alice-ws-a@example.com",
        password="StrongPassword!A1",
        workspace_name="Workspace A",
        is_admin=False,
        roles=full_roles,
    )
    _user_b_id, ws_b = seed_workspace_user(
        app,
        email="bob-ws-b@example.com",
        password="StrongPassword!B2",
        workspace_name="Workspace B",
        is_admin=False,
        roles=full_roles,
    )

    client_a, hdr_a, _ = login_client(app, "alice-ws-a@example.com", "StrongPassword!A1")
    client_b, hdr_b, _ = login_client(app, "bob-ws-b@example.com", "StrongPassword!B2")

    # ------------------------------------------------------------------ Sources
    conn_resp = client_a.post(
        "/api/v1/sources/connections",
        headers=hdr_a,
        json={
            "name": "conn-a",
            "kind": "postgresql",
            "environment": "development",
            "host": "db.internal.example",
            "port": 5432,
            "database": "appdb",
            "username": "reader",
            "password": "secret-password-123",
        },
    )
    assert conn_resp.status_code == 200, conn_resp.text
    conn_a = conn_resp.json()["id"]

    csv_bytes = b"id,email\n1,alice@example.com\n2,bad-email\n"
    up_resp = client_a.post(
        "/api/v1/sources/uploads",
        headers=hdr_a,
        files={"file": ("customers.csv", csv_bytes, "text/csv")},
    )
    assert up_resp.status_code == 200, up_resp.text
    upload_a = up_resp.json()["id"]

    ds_resp = client_a.post(
        "/api/v1/sources/datasets",
        headers=hdr_a,
        json={
            "name": "customers_a",
            "source_id": upload_a,
            "kind": "file",
            "relation": "customers.csv",
            "environment": "development",
            "row_key": ["id"],
            "upload_id": upload_a,
        },
    )
    assert ds_resp.status_code == 200, ds_resp.text
    ds_a = ds_resp.json()["id"]
    ref_a = client_a.get(f"/api/v1/sources/datasets/{ds_a}").json()
    v1_a = ref_a["version_id"]

    # ---------------------------------------------------------------- Profiling
    principal_a = Principal(
        user_id=user_a_id, email="alice-ws-a@example.com", workspace_id=ws_a, roles=full_roles
    )
    prof_resp = client_a.post(
        "/api/v1/profiling/runs",
        headers=hdr_a,
        json={"ref": ref_a},
    )
    assert prof_resp.status_code == 202, prof_resp.text
    job_a = prof_resp.json()["job_id"]
    run_rec_a = app.state.container.profiling_service.run_profile(
        principal_a, DatasetRef.model_validate(ref_a)
    )
    run_a = run_rec_a.run_id
    assert run_a

    # ------------------------------------------------------------------ Quality
    rule_resp = client_a.post(
        "/api/v1/quality/rules",
        headers=hdr_a,
        json={
            "workspace_id": ws_a,
            "dataset_id": ds_a,
            "rule_code": "EMAIL_NOT_NULL",
            "name": "Email not null",
            "dimension": "completeness",
            "predicate": {"op": PredicateOp.NOT_NULL.value, "column": "email"},
        },
    )
    assert rule_resp.status_code == 200, rule_resp.text
    rule_a = rule_resp.json()["rule"]["rule_id"]

    assess_resp = client_a.post(
        "/api/v1/quality/assessments",
        headers=hdr_a,
        json={
            "workspace_id": ws_a,
            "dataset_id": ds_a,
            "version_id": ref_a["version_id"],
            "rules": [rule_resp.json()["rule"]],
        },
    )
    assert assess_resp.status_code == 200, assess_resp.text
    assess_a = assess_resp.json()["assessment_id"]

    # -------------------------------------------------------------- Remediation
    plan_resp = client_a.post(
        f"/api/v1/remediation/datasets/{ds_a}/plans",
        headers=hdr_a,
        json={
            "base_version_id": v1_a,
            "steps": [{"step_id": "s1", "fix_type": "trim", "column": "email", "params": {}}],
            "reason": "Trim whitespace",
        },
    )
    assert plan_resp.status_code == 200, plan_resp.text
    plan_a = plan_resp.json()["plan_id"]

    # ----------------------------------------------------------------- Insights
    profile_payload = client_a.get(f"/api/v1/profiling/runs/{run_a}").json()["profile"]
    for col in profile_payload["columns"]:
        col.pop("null_pct", None)
    snap_resp = client_a.post(
        "/api/v1/insights/snapshots",
        headers=hdr_a,
        json={
            "dataset_id": ds_a,
            "version_id": v1_a,
            "label": "v1",
            "profile": profile_payload,
            "assessment": assess_resp.json(),
        },
    )
    assert snap_resp.status_code == 200, snap_resp.text

    metric_resp = client_a.post(
        f"/api/v1/insights/datasets/{ds_a}/metrics",
        headers=hdr_a,
        json={"name": "Row count", "sql": "SELECT 2 AS val"},
    )
    assert metric_resp.status_code == 200, metric_resp.text
    metric_a = metric_resp.json()["metric_id"]

    rep_resp = client_a.post(
        "/api/v1/insights/reports",
        headers=hdr_a,
        json={"version_id": v1_a},
    )
    assert rep_resp.status_code == 200, rep_resp.text
    report_a = rep_resp.json()["report_id"]

    # ==========================================================================
    # Verify Workspace B user gets 404 on EVERY foreign resource in Workspace A
    # ==========================================================================

    # 1. Identity
    assert client_b.get(f"/api/v1/workspaces/{ws_a}/members").status_code == 404
    assert (
        client_b.post(
            f"/api/v1/workspaces/{ws_a}/members",
            headers=hdr_b,
            json={"user_id": user_a_id, "roles": ["viewer"]},
        ).status_code
        == 404
    )
    assert (
        client_b.delete(
            f"/api/v1/workspaces/{ws_a}/members/{user_a_id}",
            headers=hdr_b,
        ).status_code
        == 404
    )
    assert (
        client_b.post(
            "/api/v1/workspaces/switch",
            headers=hdr_b,
            json={"workspace_id": ws_a},
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/audit?workspace_id={ws_a}").status_code == 404

    # 2. Sources
    assert [c["id"] for c in client_b.get("/api/v1/sources/connections").json()["items"]] == []
    assert client_b.get(f"/api/v1/sources/connections/{conn_a}").status_code == 404
    assert (
        client_b.delete(f"/api/v1/sources/connections/{conn_a}", headers=hdr_b).status_code == 404
    )
    assert (
        client_b.post(f"/api/v1/sources/connections/{conn_a}/test", headers=hdr_b).status_code
        == 404
    )
    assert (
        client_b.post(
            f"/api/v1/sources/connections/{conn_a}/catalog/refresh", headers=hdr_b
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/sources/connections/{conn_a}/catalog/tables").status_code == 404
    assert client_b.get(f"/api/v1/sources/connections/{conn_a}/relationships").status_code == 404
    assert (
        client_b.post(
            f"/api/v1/sources/connections/{conn_a}/query",
            headers=hdr_b,
            json={"sql": "SELECT 1"},
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/sources/datasets/{ds_a}").status_code == 404
    assert (
        client_b.put(
            f"/api/v1/sources/datasets/{ds_a}/row-key",
            headers=hdr_b,
            json={"columns": ["id"]},
        ).status_code
        == 404
    )

    # 3. Profiling
    assert client_b.get(f"/api/v1/profiling/runs/{run_a}").status_code == 404
    assert client_b.get(f"/api/v1/profiling/datasets/{ds_a}/latest").status_code == 404
    assert client_b.get(f"/api/v1/profiling/runs/{run_a}/columns/email").status_code == 404

    # 4. Quality
    assert client_b.get(f"/api/v1/quality/rules?workspace_id={ws_a}").status_code == 404
    assert (
        client_b.post(
            "/api/v1/quality/rules",
            headers=hdr_b,
            json={
                "workspace_id": ws_a,
                "rule_code": "X",
                "name": "X",
                "dimension": "completeness",
                "predicate": {"op": PredicateOp.NOT_NULL.value, "column": "email"},
            },
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/quality/rules/{rule_a}?workspace_id={ws_b}").status_code == 404
    assert (
        client_b.patch(
            f"/api/v1/quality/rules/{rule_a}",
            headers=hdr_b,
            json={"workspace_id": ws_b, "name": "Hacked"},
        ).status_code
        == 404
    )
    assert (
        client_b.delete(
            f"/api/v1/quality/rules/{rule_a}?workspace_id={ws_b}", headers=hdr_b
        ).status_code
        == 404
    )
    assert (
        client_b.post(
            "/api/v1/quality/assessments",
            headers=hdr_b,
            json={"workspace_id": ws_b, "dataset_id": ds_a},
        ).status_code
        == 404
    )
    assert (
        client_b.get(f"/api/v1/quality/assessments/{assess_a}?workspace_id={ws_b}").status_code
        == 404
    )
    assert (
        client_b.get(
            f"/api/v1/quality/datasets/{ds_a}/assessments/latest?workspace_id={ws_b}"
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/quality/issues?workspace_id={ws_a}").status_code == 404
    assert (
        client_b.get(
            f"/api/v1/quality/datasets/{ds_a}/rules/{rule_a}/affected-rows?workspace_id={ws_b}"
        ).status_code
        == 404
    )

    # 5. Remediation
    assert client_b.get(f"/api/v1/remediation/datasets/{ds_a}/versions").json() == []
    assert client_b.get(f"/api/v1/remediation/datasets/{ds_a}/plans").json() == []
    assert (
        client_b.post(
            f"/api/v1/remediation/datasets/{ds_a}/plans",
            headers=hdr_b,
            json={"base_version_id": v1_a, "steps": []},
        ).status_code
        == 404
    )
    assert (
        client_b.post(f"/api/v1/remediation/plans/{plan_a}/submit", headers=hdr_b).status_code
        == 404
    )
    assert (
        client_b.post(f"/api/v1/remediation/plans/{plan_a}/approve", headers=hdr_b).status_code
        == 404
    )
    assert (
        client_b.post(
            f"/api/v1/remediation/plans/{plan_a}/reject",
            headers=hdr_b,
            json={"reason": "no"},
        ).status_code
        == 404
    )
    assert (
        client_b.post(f"/api/v1/remediation/plans/{plan_a}/apply", headers=hdr_b).status_code == 404
    )
    assert (
        client_b.post(f"/api/v1/remediation/plans/{plan_a}/revert", headers=hdr_b).status_code
        == 404
    )

    # 6. Insights
    assert client_b.get(f"/api/v1/insights/snapshots/{v1_a}").status_code == 404
    assert client_b.get(f"/api/v1/insights/datasets/{ds_a}/snapshots").json() == []
    assert client_b.get(f"/api/v1/insights/metrics/{metric_a}").status_code == 404
    assert (
        client_b.patch(
            f"/api/v1/insights/metrics/{metric_a}",
            headers=hdr_b,
            json={"name": "Hacked"},
        ).status_code
        == 404
    )
    assert client_b.delete(f"/api/v1/insights/metrics/{metric_a}", headers=hdr_b).status_code == 404
    assert (
        client_b.post(
            "/api/v1/insights/compare",
            headers=hdr_b,
            json={"baseline_version_id": v1_a, "current_version_id": v1_a},
        ).status_code
        == 404
    )
    assert client_b.get(f"/api/v1/insights/reports/{report_a}").status_code == 404
    assert client_b.get(f"/api/v1/insights/reports/{report_a}/download").status_code == 404

    # 7. Jobs
    assert client_b.get(f"/api/v1/jobs/{job_a}").status_code == 404
    assert client_b.post(f"/api/v1/jobs/{job_a}/cancel", headers=hdr_b).status_code == 404
