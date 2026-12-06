"""API router tests for the insights module (T6.7)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from dq.contracts.enums import CheckStatus, Dimension, Role
from dq.contracts.models import (
    Assessment,
    ColumnProfile,
    DimensionScore,
    Principal,
    QualityScore,
    RuleResult,
    TableProfile,
)
from dq.insights.adapters.repo import InMemoryInsightsRepo
from dq.insights.api import create_insights_router
from dq.insights.service import InsightsService
from dq.platform.clock import FixedClock
from dq.platform.errors import AppError
from dq.testing.fakes import FakeAuditLog, FakeAuthorizer

pytestmark = pytest.mark.unit


def _build_client(role: Role = Role.DATA_STEWARD) -> TestClient:
    repo = InMemoryInsightsRepo()
    service = InsightsService(
        repo=repo,
        authorizer=FakeAuthorizer(),
        audit_log=FakeAuditLog(),
        clock=FixedClock(datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)),
        pdf_backend=lambda html, fetcher: b"%PDF-1.4\n%mock",
    )
    principal = Principal(
        user_id="u1",
        email="u1@example.com",
        workspace_id="ws-1",
        roles=[role],
    )

    app = FastAPI()

    @app.exception_handler(AppError)
    def handle_app_error(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    router = create_insights_router(
        get_service=lambda: service,
        get_principal=lambda: principal,
    )
    app.include_router(router)
    return TestClient(app)


def test_insights_api_end_to_end() -> None:
    client = _build_client(Role.DATA_STEWARD)

    # Create, list, get, update saved metric
    res = client.post(
        "/insights/datasets/ds-1/metrics",
        json={"name": "null_emails", "sql": "SELECT COUNT(*) FROM {{relation}}", "unit": "rows"},
    )
    assert res.status_code == 200
    metric_id = res.json()["metric_id"]

    assert len(client.get("/insights/datasets/ds-1/metrics").json()) == 1
    assert client.get(f"/insights/metrics/{metric_id}").json()["name"] == "null_emails"
    assert (
        client.patch(f"/insights/metrics/{metric_id}", json={"description": "desc"}).json()[
            "description"
        ]
        == "desc"
    )
    assert client.delete(f"/insights/metrics/{metric_id}").status_code == 204

    # Capture two snapshots
    for ver, overall in [("v1", 80.0), ("v2", 92.0)]:
        profile = TableProfile(
            dataset_id="ds-1",
            version_id=ver,
            row_count=100,
            columns=[ColumnProfile(name="email", data_type="utf8", row_count=100, null_count=5)],
        ).model_dump(mode="json", exclude={"columns": {"__all__": {"null_pct"}}})
        assessment = Assessment(
            assessment_id=f"ass-{ver}",
            dataset_id="ds-1",
            version_id=ver,
            results=[
                RuleResult(
                    rule_id="r1",
                    status=CheckStatus.PASSED,
                    checked_rows=100,
                    violations=0,
                    violation_pct=0.0,
                )
            ],
            score=QualityScore(
                overall=overall,
                label="Healthy",
                dimensions=[
                    DimensionScore(
                        dimension=Dimension.COMPLETENESS, score=overall, rules_evaluated=1
                    )
                ],
            ),
        ).model_dump(mode="json")
        snap_res = client.post(
            "/insights/snapshots",
            json={
                "dataset_id": "ds-1",
                "version_id": ver,
                "label": ver,
                "profile": profile,
                "assessment": assessment,
            },
        )
        assert snap_res.status_code == 200

    assert len(client.get("/insights/datasets/ds-1/snapshots").json()) == 2
    assert client.get("/insights/snapshots/v1").json()["version_id"] == "v1"

    # Compare
    cmp_res = client.post(
        "/insights/compare",
        json={"baseline_version_id": "v1", "current_version_id": "v2"},
    )
    assert cmp_res.status_code == 200
    assert cmp_res.json()["result"]["baseline_version_id"] == "v1"

    # Generate and download reports
    rep_res = client.post(
        "/insights/reports",
        json={"version_id": "v2", "baseline_version_id": "v1"},
    )
    assert rep_res.status_code == 200
    report_id = rep_res.json()["report_id"]

    assert client.get(f"/insights/reports/{report_id}").status_code == 200
    html_dl = client.get(f"/insights/reports/{report_id}/download?format=html")
    assert html_dl.status_code == 200
    assert "text/html" in html_dl.headers["content-type"]

    pdf_dl = client.get(f"/insights/reports/{report_id}/download?format=pdf")
    assert pdf_dl.status_code == 200
    assert pdf_dl.content.startswith(b"%PDF-1.4")

    csv_dl = client.get(f"/insights/reports/{report_id}/download?format=issues_csv")
    assert csv_dl.status_code == 200

    rem_dl = client.get(f"/insights/reports/{report_id}/download?format=remediation_csv")
    assert rem_dl.status_code == 200
