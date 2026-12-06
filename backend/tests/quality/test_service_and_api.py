"""Tests for QualityService, SqlQualityRepository, Investigate, Export, and API router."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from dq.contracts.enums import (
    Dimension,
    ErrorCode,
    PredicateOp,
    Role,
    SourceKind,
)
from dq.contracts.models import DatasetRef, Predicate, Principal, RuleSpec
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError
from dq.quality.adapters.polars_engine import PolarsEngine
from dq.quality.adapters.repo import InMemoryQualityRepository, SqlQualityRepository
from dq.quality.api import (
    get_current_principal,
    get_dataset_ref_resolver,
    get_quality_service,
    router,
)
from dq.quality.service import QualityService
from dq.testing.fakes import (
    FakeAuditLog,
    FakeAuthorizer,
    FakeClock,
    FakeDatasetReader,
    FakeProgressReporter,
)


def _principal(role: Role = Role.DATA_STEWARD, workspace_id: str = "ws1") -> Principal:
    return Principal(
        user_id="u1",
        email="user@example.com",
        workspace_id=workspace_id,
        roles=[role],
    )


def _build_service(
    df: pl.DataFrame,
    *,
    db_path: Path | None = None,
) -> tuple[QualityService, DatasetRef, FakeAuditLog]:
    clk = FakeClock(datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC))
    reader = FakeDatasetReader({"d1": df})
    engine = PolarsEngine(reader, clock=clk)
    audit = FakeAuditLog()
    if db_path is not None:
        sqla_engine = create_metadata_engine(f"sqlite:///{db_path}")
        Base.metadata.create_all(sqla_engine)
        repo: InMemoryQualityRepository | SqlQualityRepository = SqlQualityRepository(
            create_session_factory(sqla_engine)
        )
    else:
        repo = InMemoryQualityRepository()
    svc = QualityService(
        repo=repo,
        authorizer=FakeAuthorizer(),
        audit_log=audit,
        default_engine=engine,
        clock=clk,
    )
    ref = DatasetRef(
        dataset_id="d1",
        version_id="v1",
        source_id="s1",
        kind=SourceKind.FILE,
        relation="memory",
        row_key=["id"],
    )
    return svc, ref, audit


@pytest.mark.unit
def test_custom_rule_crud_versioning_and_workspace_isolation(tmp_path: Path) -> None:
    df = pl.DataFrame({"id": [1, 2], "email": ["a@b.com", "bad"]})
    svc, _, audit = _build_service(df, db_path=tmp_path / "q1.db")
    p = _principal(Role.ANALYST, "ws1")

    rule, ver = svc.create_custom_rule(
        p,
        workspace_id="ws1",
        dataset_id="d1",
        rule_code="CUSTOM_01",
        name="Email required",
        dimension=Dimension.COMPLETENESS,
        predicate_data={"op": "not_null", "column": "email"},
        available_columns=["id", "email"],
    )
    assert ver == 1
    assert rule.enabled is True

    updated, ver2 = svc.update_custom_rule(
        p,
        workspace_id="ws1",
        rule_id=rule.rule_id,
        name="Email non-blank",
        predicate_data={"op": "not_blank", "column": "email"},
        available_columns=["id", "email"],
    )
    assert ver2 == 2
    assert updated.predicate.op == PredicateOp.NOT_BLANK

    disabled = svc.set_rule_enabled(p, workspace_id="ws1", rule_id=rule.rule_id, enabled=False)
    assert disabled.enabled is False

    # Foreign workspace -> 404 NOT_FOUND
    other_user = _principal(Role.ANALYST, "ws2")
    with pytest.raises(AppError) as exc:
        svc.get_rule(other_user, workspace_id="ws1", rule_id=rule.rule_id)
    assert exc.value.code == ErrorCode.NOT_FOUND

    svc.delete_rule(p, workspace_id="ws1", rule_id=rule.rule_id)
    assert audit.verify_chain() is True


@pytest.mark.unit
def test_assess_parallel_error_isolation_and_cancellation() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "email": ["a@b.com", "bad", None]})
    svc, ref, _ = _build_service(df)
    p = _principal(Role.ANALYST, "ws1")

    rules = [
        RuleSpec(
            rule_id="r_ok",
            rule_code="NOT_NULL_01",
            name="email not null",
            dimension=Dimension.COMPLETENESS,
            columns=["email"],
            predicate=Predicate(op=PredicateOp.NOT_NULL, column="email"),
        ),
        RuleSpec(
            rule_id="r_bad_col",
            rule_code="MISSING_COL",
            name="dropped column",
            dimension=Dimension.VALIDITY,
            columns=["missing_col"],
            predicate=Predicate(op=PredicateOp.NOT_NULL, column="missing_col"),
        ),
    ]
    progress = FakeProgressReporter()
    assessment = svc.assess(
        p,
        workspace_id="ws1",
        ref=ref,
        rules=rules,
        progress=progress,
        max_workers=2,
    )
    assert len(assessment.results) == 2
    assert assessment.results[0].violations == 1
    assert assessment.results[1].error is not None
    assert progress.updates[-1][0] == 100.0

    # Cooperative cancellation
    cancelled_prog = FakeProgressReporter()
    cancelled_prog.cancel()
    with pytest.raises(AppError) as exc:
        svc.assess(p, workspace_id="ws1", ref=ref, rules=rules, progress=cancelled_prog)
    assert exc.value.code == ErrorCode.JOB_CANCELLED


@pytest.mark.unit
def test_investigate_accepted_values_html_plain_and_export_cap(tmp_path: Path) -> None:
    df = pl.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "<script>col</script>": [
                "<script>alert(1)</script>",
                "allowed_special",
                "bad_val",
                "bad_val_2",
            ],
        }
    )
    svc, ref, _ = _build_service(df, db_path=tmp_path / "q2.db")
    steward = _principal(Role.DATA_STEWARD, "ws1")
    viewer = _principal(Role.VIEWER, "ws1")

    rule, _ = svc.create_custom_rule(
        steward,
        workspace_id="ws1",
        dataset_id="d1",
        rule_code="HTML_VAL",
        name="Regex check",
        dimension=Dimension.VALIDITY,
        predicate_data={
            "op": "matches_regex",
            "column": "<script>col</script>",
            "args": {"pattern": "^ok$"},
        },
    )
    a1 = svc.assess(steward, workspace_id="ws1", ref=ref, rules=[rule])
    assert a1.results[0].violations == 4

    # Mark "allowed_special" as accepted -> excluded from subsequent runs & affected rows
    val_hash = svc.mark_value_accepted(
        steward,
        workspace_id="ws1",
        dataset_id="d1",
        rule_id=rule.rule_id,
        column="<script>col</script>",
        value="allowed_special",
        reason="Known exception",
    )
    assert len(val_hash) == 64

    a2 = svc.assess(steward, workspace_id="ws1", ref=ref, rules=[rule])
    assert a2.results[0].violations == 3

    # Search and HTML/script plain data check
    page = svc.list_affected_rows(
        steward,
        workspace_id="ws1",
        ref=ref,
        rule_id=rule.rule_id,
        search="alert(1)",
    )
    assert page.total == 1
    assert page.items[0].values["<script>col</script>"] == "<script>alert(1)</script>"

    # Viewer cannot export rows (requires report:export_rows)
    with pytest.raises(AppError) as exc:
        svc.export_affected_rows(viewer, workspace_id="ws1", ref=ref, rule_id=rule.rule_id)
    assert exc.value.code == ErrorCode.FORBIDDEN

    # Steward can export, capped at max_rows=2
    csv_text = "".join(
        svc.export_affected_rows(
            steward, workspace_id="ws1", ref=ref, rule_id=rule.rule_id, fmt="csv", max_rows=2
        )
    )
    lines = [ln for ln in csv_text.strip().splitlines() if ln]
    assert len(lines) == 3  # header + 2 rows


@pytest.mark.unit
def test_quality_api_router_endpoints() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "email": ["a@b.com", "bad", None]})
    svc, ref, _ = _build_service(df)
    steward = _principal(Role.DATA_STEWARD, "ws1")

    app = FastAPI()

    @app.exception_handler(AppError)
    async def _handle_app_error(_req: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    app.include_router(router)
    app.dependency_overrides[get_quality_service] = lambda: svc
    app.dependency_overrides[get_current_principal] = lambda: steward
    app.dependency_overrides[get_dataset_ref_resolver] = lambda: lambda _d, _v: ref

    client = TestClient(app)

    # Create rule
    resp = client.post(
        "/quality/rules",
        json={
            "workspace_id": "ws1",
            "dataset_id": "d1",
            "rule_code": "NN_EMAIL",
            "name": "Email not null",
            "dimension": "completeness",
            "predicate": {"op": "not_null", "column": "email"},
        },
    )
    assert resp.status_code == 200
    rule_id = resp.json()["rule"]["rule_id"]

    # Run assessment
    resp_a = client.post(
        "/quality/assessments",
        json={"workspace_id": "ws1", "dataset_id": "d1"},
    )
    assert resp_a.status_code == 200
    assessment_id = resp_a.json()["assessment_id"]

    assert client.get(f"/quality/assessments/{assessment_id}?workspace_id=ws1").status_code == 200
    assert client.get("/quality/datasets/d1/assessments/latest?workspace_id=ws1").status_code == 200

    # List & disposition issue
    issues = client.get("/quality/issues?workspace_id=ws1&dataset_id=d1").json()
    assert len(issues) == 1
    issue_id = issues[0]["issue_id"]
    disp = client.post(
        f"/quality/issues/{issue_id}/disposition",
        json={"workspace_id": "ws1", "status": "in_review", "reason": "Investigating"},
    )
    assert disp.status_code == 200
    assert disp.json()["status"] == "in_review"

    # Affected rows & export
    aff = client.get(f"/quality/datasets/d1/rules/{rule_id}/affected-rows?workspace_id=ws1")
    assert aff.status_code == 200
    assert aff.json()["total"] == 1

    exp_resp = client.get(
        f"/quality/datasets/d1/rules/{rule_id}/affected-rows/export?workspace_id=ws1&fmt=jsonl"
    )
    assert exp_resp.status_code == 200
    assert "Null value" in exp_resp.text
