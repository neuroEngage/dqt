"""End-to-end vertical slice acceptance test (T10.6, ARCHITECTURE section 3).

Exercises the full workflow through the real FastAPI ``create_app(..., use_fakes=True)`` API:
upload golden CSV -> register dataset v1 -> profile -> assess -> list issues ->
read affected rows -> mark one value valid -> propose fix -> same user cannot approve ->
steward approves -> v2 created -> re-assess -> snapshot -> compare v1/v2 ->
report HTML+CSV (and PDF if WeasyPrint GTK is available, else clean error) ->
audit chain verifies -> viewer cannot propose.
"""

from __future__ import annotations

from pathlib import Path

from tests.golden.generate import generate_golden_data
from tests.integration.conftest import (
    build_integration_app,
    login_client,
    seed_workspace_user,
)

from dq.contracts.enums import PredicateOp, Role
from dq.contracts.models import DatasetRef, Principal


def test_vertical_slice_end_to_end(tmp_path: Path) -> None:  # noqa: PLR0915
    """Run the full vertical slice acceptance workflow through the FastAPI API."""
    app = build_integration_app(tmp_path)

    # 1. Seed Admin/Analyst, Data Steward, and Viewer in one workspace
    admin_id, ws_id = seed_workspace_user(
        app,
        email="analyst@example.com",
        password="AnalystPassword!123",
        workspace_name="Vertical Slice WS",
        is_admin=True,
        roles=[Role.ADMIN, Role.SOURCE_MANAGER, Role.ANALYST],
    )
    seed_workspace_user(
        app,
        email="steward@example.com",
        password="StewardPassword!123",
        workspace_id=ws_id,
        is_admin=False,
        roles=[Role.DATA_STEWARD],
    )
    seed_workspace_user(
        app,
        email="viewer@example.com",
        password="ViewerPassword!123",
        workspace_id=ws_id,
        is_admin=False,
        roles=[Role.VIEWER],
    )

    admin_client, admin_hdr, _ = login_client(app, "analyst@example.com", "AnalystPassword!123")
    steward_client, steward_hdr, _ = login_client(app, "steward@example.com", "StewardPassword!123")
    viewer_client, viewer_hdr, _ = login_client(app, "viewer@example.com", "ViewerPassword!123")

    # 2. Generate golden CSV and upload
    frames, _manifest = generate_golden_data(rows=100, seed=42)
    customers_df = frames["customers"]
    csv_bytes = customers_df.write_csv().encode("utf-8")

    up_resp = admin_client.post(
        "/api/v1/sources/uploads",
        headers=admin_hdr,
        files={"file": ("customers.csv", csv_bytes, "text/csv")},
    )
    assert up_resp.status_code == 200, up_resp.text
    upload_id = up_resp.json()["id"]

    # 3. Register dataset v1
    ds_resp = admin_client.post(
        "/api/v1/sources/datasets",
        headers=admin_hdr,
        json={
            "name": "golden_customers",
            "source_id": upload_id,
            "kind": "file",
            "relation": "customers.csv",
            "environment": "development",
            "row_key": ["customer_id"],
            "upload_id": upload_id,
        },
    )
    assert ds_resp.status_code == 200, ds_resp.text
    dataset_id = ds_resp.json()["id"]
    ref_v1 = admin_client.get(f"/api/v1/sources/datasets/{dataset_id}").json()

    admin_principal = Principal(
        user_id=admin_id,
        email="analyst@example.com",
        workspace_id=ws_id,
        roles=[Role.ADMIN, Role.SOURCE_MANAGER, Role.ANALYST],
        is_admin=True,
    )
    v1_id = ref_v1["version_id"]

    # 4. Profile v1
    prof_start = admin_client.post(
        "/api/v1/profiling/runs",
        headers=admin_hdr,
        json={"ref": ref_v1},
    )
    assert prof_start.status_code == 202, prof_start.text
    run_rec = app.state.container.profiling_service.run_profile(
        admin_principal, DatasetRef.model_validate(ref_v1)
    )
    profile_resp = admin_client.get(f"/api/v1/profiling/runs/{run_rec.run_id}")
    assert profile_resp.status_code == 200, profile_resp.text
    profile_payload = profile_resp.json()["profile"]
    for col in profile_payload["columns"]:
        col.pop("null_pct", None)

    # 5. Assess v1
    rule_resp = admin_client.post(
        "/api/v1/quality/rules",
        headers=admin_hdr,
        json={
            "workspace_id": ws_id,
            "dataset_id": dataset_id,
            "rule_code": "EMAIL_FORMAT_CUSTOM",
            "name": "Email format valid",
            "dimension": "validity",
            "predicate": {
                "op": PredicateOp.MATCHES_REGEX.value,
                "column": "email",
                "args": {"pattern": r"^[^@\s]+@[^@\s]+\.[^@\s]+$"},
            },
            "warn_pct": 0.0,
            "fail_pct": 0.0,
        },
    )
    assert rule_resp.status_code == 200, rule_resp.text
    rule_obj = rule_resp.json()["rule"]
    rule_id = rule_obj["rule_id"]

    assess_v1_resp = admin_client.post(
        "/api/v1/quality/assessments",
        headers=admin_hdr,
        json={
            "workspace_id": ws_id,
            "dataset_id": dataset_id,
            "version_id": v1_id,
            "rules": [rule_obj],
            "profile": profile_payload,
        },
    )
    assert assess_v1_resp.status_code == 200, assess_v1_resp.text
    assess_v1 = assess_v1_resp.json()

    # 6. List issues
    issues_resp = admin_client.get(
        f"/api/v1/quality/issues?workspace_id={ws_id}&dataset_id={dataset_id}"
    )
    assert issues_resp.status_code == 200, issues_resp.text
    issues = issues_resp.json()
    assert len(issues) >= 1
    issue_id = issues[0]["issue_id"]

    # 7. Read affected rows
    affected_resp = admin_client.get(
        f"/api/v1/quality/datasets/{dataset_id}/rules/{rule_id}/affected-rows"
        f"?workspace_id={ws_id}&limit=10"
    )
    assert affected_resp.status_code == 200, affected_resp.text
    affected_page = affected_resp.json()
    assert affected_page["total"] >= 1
    first_bad_val = str(affected_page["items"][0]["values"].get("email") or "N/A")

    # 8. Mark one value valid
    accept_resp = admin_client.post(
        f"/api/v1/quality/datasets/{dataset_id}/rules/{rule_id}/accepted-values",
        headers=admin_hdr,
        json={
            "workspace_id": ws_id,
            "column": "email",
            "value": first_bad_val,
            "reason": "Reviewed as acceptable",
        },
    )
    assert accept_resp.status_code == 200, accept_resp.text
    assert accept_resp.json()["value_hash"]

    # 9. Viewer cannot propose a fix
    viewer_plan_resp = viewer_client.post(
        f"/api/v1/remediation/datasets/{dataset_id}/plans",
        headers=viewer_hdr,
        json={
            "base_version_id": v1_id,
            "steps": [{"step_id": "s1", "fix_type": "trim", "column": "email", "params": {}}],
        },
    )
    assert viewer_plan_resp.status_code == 403, viewer_plan_resp.text

    # 10. Propose fix (by admin/analyst)
    plan_resp = admin_client.post(
        f"/api/v1/remediation/datasets/{dataset_id}/plans",
        headers=admin_hdr,
        json={
            "base_version_id": v1_id,
            "issue_id": issue_id,
            "steps": [
                {
                    "step_id": "s1",
                    "fix_type": "replace_invalid",
                    "column": "email",
                    "params": {
                        "invalid_values": ["N/A", "na", "none", "-", "?"],
                        "replacement": "Not available",
                    },
                }
            ],
            "reason": "Replace placeholder emails with review-safe label",
        },
    )
    assert plan_resp.status_code == 200, plan_resp.text
    plan_id = plan_resp.json()["plan_id"]

    submit_resp = admin_client.post(
        f"/api/v1/remediation/plans/{plan_id}/submit",
        headers=admin_hdr,
    )
    assert submit_resp.status_code == 200, submit_resp.text
    assert submit_resp.json()["state"] == "proposed"

    # 11. Same user cannot approve (maker-checker)
    self_approve_resp = admin_client.post(
        f"/api/v1/remediation/plans/{plan_id}/approve",
        headers=admin_hdr,
    )
    assert self_approve_resp.status_code == 403, self_approve_resp.text

    # 12. Steward approves -> apply -> v2 created
    steward_approve_resp = steward_client.post(
        f"/api/v1/remediation/plans/{plan_id}/approve",
        headers=steward_hdr,
    )
    assert steward_approve_resp.status_code == 200, steward_approve_resp.text
    assert steward_approve_resp.json()["state"] == "approved"

    apply_resp = steward_client.post(
        f"/api/v1/remediation/plans/{plan_id}/apply",
        headers=steward_hdr,
    )
    assert apply_resp.status_code == 200, apply_resp.text
    v2_obj = apply_resp.json()["version"]
    assert v2_obj["version_num"] == 2
    assert v2_obj["label"] == "v2"
    v2_id = v2_obj["version_id"]

    # 13. Re-assess v2
    assess_v2_resp = admin_client.post(
        "/api/v1/quality/assessments",
        headers=admin_hdr,
        json={
            "workspace_id": ws_id,
            "dataset_id": dataset_id,
            "version_id": v2_id,
            "rules": [rule_obj],
            "profile": profile_payload,
        },
    )
    assert assess_v2_resp.status_code == 200, assess_v2_resp.text
    assess_v2 = assess_v2_resp.json()

    # 14. Snapshot v1 and v2
    snap_v1_resp = admin_client.post(
        "/api/v1/insights/snapshots",
        headers=admin_hdr,
        json={
            "dataset_id": dataset_id,
            "version_id": v1_id,
            "label": "v1",
            "profile": profile_payload,
            "assessment": assess_v1,
        },
    )
    assert snap_v1_resp.status_code == 200, snap_v1_resp.text

    snap_v2_resp = admin_client.post(
        "/api/v1/insights/snapshots",
        headers=admin_hdr,
        json={
            "dataset_id": dataset_id,
            "version_id": v2_id,
            "label": "v2",
            "parent_version_id": v1_id,
            "recipe_hash": v2_obj["recipe"]["recipe_hash"],
            "profile": profile_payload,
            "assessment": assess_v2,
        },
    )
    assert snap_v2_resp.status_code == 200, snap_v2_resp.text

    # 15. Compare v1/v2
    cmp_resp = admin_client.post(
        "/api/v1/insights/compare",
        headers=admin_hdr,
        json={"baseline_version_id": v1_id, "current_version_id": v2_id},
    )
    assert cmp_resp.status_code == 200, cmp_resp.text
    cmp_result = cmp_resp.json()["result"]
    assert cmp_result["baseline_version_id"] == v1_id
    assert cmp_result["current_version_id"] == v2_id

    # 16. Report HTML + CSV (and PDF if WeasyPrint GTK is available, else clean error)
    audit_events = admin_client.get(f"/api/v1/audit?workspace_id={ws_id}&limit=50").json()["items"]
    rep_resp = admin_client.post(
        "/api/v1/insights/reports",
        headers=admin_hdr,
        json={
            "version_id": v2_id,
            "baseline_version_id": v1_id,
            "issues": issues,
            "audit_events": audit_events,
        },
    )
    assert rep_resp.status_code == 200, rep_resp.text
    report_id = rep_resp.json()["report_id"]

    html_dl = admin_client.get(f"/api/v1/insights/reports/{report_id}/download?format=html")
    assert html_dl.status_code == 200, html_dl.text
    assert "<html" in html_dl.text.lower()

    csv_dl = admin_client.get(f"/api/v1/insights/reports/{report_id}/download?format=issues_csv")
    assert csv_dl.status_code == 200, csv_dl.text
    assert "issue_id" in csv_dl.text.lower() or "rule" in csv_dl.text.lower()

    pdf_dl = admin_client.get(f"/api/v1/insights/reports/{report_id}/download?format=pdf")
    if pdf_dl.status_code == 200:
        assert pdf_dl.content.startswith(b"%PDF")
    else:
        # Clean error envelope when WeasyPrint native GTK libs are absent on Windows
        assert pdf_dl.status_code in (400, 422, 500)
        assert "code" in pdf_dl.json()
        assert "request_id" in pdf_dl.json()

    # 17. Audit chain verifies
    verify_resp = admin_client.get("/api/v1/audit/verify")
    assert verify_resp.status_code == 200, verify_resp.text
    assert verify_resp.json()["valid"] is True
