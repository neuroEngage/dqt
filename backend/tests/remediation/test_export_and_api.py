"""Unit tests for T5.7 Export/materialize and T5.8 FastAPI remediation router."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dq.contracts.enums import ErrorCode, Role, SourceKind
from dq.contracts.models import ColumnProfile, Principal, RecipeStep, TableProfile
from dq.platform.errors import AppError
from dq.remediation.adapters.export import export_version
from dq.remediation.api import get_current_principal, get_remediation_service, router
from dq.remediation.service import RemediationService
from dq.testing.fakes import (
    FakeAuditLog,
    FakeAuthorizer,
    FakeClock,
    FakeDatasetReader,
    FakeProgressReporter,
)


def _principal(user_id: str, roles: list[Role]) -> Principal:
    return Principal(
        user_id=user_id,
        email=f"{user_id}@example.com",
        workspace_id="ws1",
        roles=roles,
    )


@pytest.mark.unit
def test_export_parquet_byte_identical_csv_size_cap_and_sandbox_off(tmp_path: Path) -> None:
    reader = FakeDatasetReader()
    df = pl.DataFrame({"id": [1, 2, 3], "name": ["  alice ", "bob  ", " carol"]})
    reader.register("ds1", df)

    svc = RemediationService(
        reader=reader,
        authorizer=FakeAuthorizer(),
        audit_log=FakeAuditLog(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    src_mgr = _principal("mgr", [Role.SOURCE_MANAGER])
    analyst = _principal("ana", [Role.ANALYST])
    steward = _principal("stw", [Role.DATA_STEWARD])

    v1 = svc.register_initial_version(
        src_mgr, dataset_id="ds1", source_id="s1", kind=SourceKind.FILE, relation="users"
    )
    plan = svc.create_plan(
        analyst,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="1", fix_type="trim", column="name")],
    )
    svc.submit_plan(analyst, plan.plan_id)
    svc.approve_plan(steward, plan.plan_id)
    _, v2 = svc.apply_plan(steward, plan.plan_id)

    # Same recipe on same base -> byte-identical Parquet
    p1 = tmp_path / "out1.parquet"
    p2 = tmp_path / "out2.parquet"
    progress = FakeProgressReporter()
    r1 = svc.export_dataset_version(
        steward, "ds1", v2.version_id, p1, fmt="parquet", progress=progress
    )
    svc.export_dataset_version(steward, "ds1", v2.version_id, p2, fmt="parquet")
    assert r1.rows == 3
    assert p1.read_bytes() == p2.read_bytes()
    assert progress.updates

    # CSV chunked export
    csv_path = tmp_path / "out.csv"
    r_csv = export_version(
        reader, svc.resolve_ref(steward, "ds1", v2.version_id), csv_path, fmt="csv", chunk_rows=2
    )
    assert r_csv.rows == 3
    assert "alice" in csv_path.read_text(encoding="utf-8")

    # Size cap enforced and atomic (no output file left behind)
    capped = tmp_path / "capped.csv"
    with pytest.raises(AppError) as e_cap:
        svc.export_dataset_version(steward, "ds1", v2.version_id, capped, fmt="csv", max_bytes=5)
    assert e_cap.value.code == ErrorCode.FILE_TOO_LARGE
    assert not capped.exists()

    # Sandbox-schema write is OFF
    with pytest.raises(AppError) as e_sb:
        svc.write_to_sandbox(steward, "ds1", v2.version_id, schema="sandbox", table="users_v2")
    assert e_sb.value.code == ErrorCode.FORBIDDEN
    assert "not enabled" in e_sb.value.message.lower()


@pytest.mark.unit
def test_remediation_api_routes() -> None:
    reader = FakeDatasetReader()
    reader.register("ds1", pl.DataFrame({"id": [1, 2], "name": [" alice ", "bob"]}))
    svc = RemediationService(
        reader=reader,
        authorizer=FakeAuthorizer(),
        audit_log=FakeAuditLog(),
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
    )
    mgr = _principal("mgr", [Role.SOURCE_MANAGER])
    analyst = _principal("ana", [Role.ANALYST])
    steward = _principal("stw", [Role.DATA_STEWARD])
    v1 = svc.register_initial_version(
        mgr,
        dataset_id="ds1",
        source_id="s1",
        kind=SourceKind.FILE,
        relation="users",
        row_key=["id"],
    )

    active_user: list[Principal] = [analyst]
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_remediation_service] = lambda: svc
    app.dependency_overrides[get_current_principal] = lambda: active_user[0]

    client = TestClient(app)

    # Handlers catalogue
    resp = client.get("/remediation/handlers")
    assert resp.status_code == 200
    assert len(resp.json()) == 14

    # Recommendations
    prof = TableProfile(
        dataset_id="ds1",
        version_id=v1.version_id,
        row_count=2,
        columns=[ColumnProfile(name="amt", data_type="Int64", row_count=2, skewness=2.0)],
    )
    resp = client.post(
        "/remediation/recommendations",
        json=prof.model_dump(mode="json", exclude={"columns": {"__all__": {"null_pct"}}}),
    )
    assert resp.status_code == 200
    assert any(r["fix_type"] == "impute_numeric" for r in resp.json())

    # Preview
    resp = client.post(
        f"/remediation/datasets/ds1/versions/{v1.version_id}/preview",
        json={"step": {"step_id": "s1", "fix_type": "trim", "column": "name"}},
    )
    assert resp.status_code == 200
    assert resp.json()["affected_rows"] == 1

    # Create + submit plan as analyst
    resp = client.post(
        "/remediation/datasets/ds1/plans",
        json={
            "base_version_id": v1.version_id,
            "steps": [{"step_id": "s1", "fix_type": "trim", "column": "name"}],
        },
    )
    assert resp.status_code == 200
    plan_id = resp.json()["plan_id"]

    assert client.post(f"/remediation/plans/{plan_id}/submit").status_code == 200

    # Approve + apply as steward
    active_user[0] = steward
    assert client.post(f"/remediation/plans/{plan_id}/approve").status_code == 200
    apply_resp = client.post(f"/remediation/plans/{plan_id}/apply")
    assert apply_resp.status_code == 200
    assert apply_resp.json()["version"]["label"] == "v2"

    # List versions & plans
    assert len(client.get("/remediation/datasets/ds1/versions").json()) == 2
    assert len(client.get("/remediation/datasets/ds1/plans").json()) == 1

    # Revert plan & restore v2
    rev_resp = client.post(f"/remediation/plans/{plan_id}/revert")
    assert rev_resp.status_code == 200
    assert rev_resp.json()["version"]["label"] == "v3"

    v2_id = apply_resp.json()["version"]["version_id"]
    rest_resp = client.post(f"/remediation/datasets/ds1/versions/{v2_id}/restore")
    assert rest_resp.status_code == 200
    assert rest_resp.json()["label"] == "v4"
