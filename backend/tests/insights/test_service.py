"""Unit tests for InsightsService, SQLGuard, permissions, audit events, and SQLAlchemy repo."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import polars as pl
import pytest

from dq.contracts.enums import (
    CheckStatus,
    Dimension,
    ErrorCode,
    Role,
)
from dq.contracts.models import (
    Assessment,
    ColumnInfo,
    ColumnProfile,
    ConnectionTestResult,
    DimensionScore,
    HistogramBin,
    Page,
    Principal,
    QualityScore,
    Relationship,
    RuleResult,
    TableInfo,
    TableProfile,
)
from dq.insights.adapters.repo import InMemoryInsightsRepo, SqlAlchemyInsightsRepo
from dq.insights.domain.sql_guard import prepare_saved_metric_sql, quote_relation
from dq.insights.domain.types import MetricDirection, ReportFormat
from dq.insights.service import InsightsService
from dq.platform.clock import FixedClock
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError
from dq.testing.fakes import FakeAuditLog, FakeAuthorizer

pytestmark = pytest.mark.unit


class _FakeConnector:
    def __init__(
        self, result_df: pl.DataFrame | None = None, *, raise_timeout: bool = False
    ) -> None:
        self._df = result_df if result_df is not None else pl.DataFrame({"val": [42]})
        self._raise_timeout = raise_timeout
        self.calls: list[tuple[str, int, int, bool]] = []

    def test(self) -> ConnectionTestResult:
        return ConnectionTestResult(ok=True)

    def list_schemas(self) -> list[str]:
        return ["public"]

    def list_tables(
        self,
        *,
        schema: str | None,
        search: str | None,
        sort: str,
        offset: int,
        limit: int,
    ) -> Page[TableInfo]:
        return Page(items=[], total=0, offset=offset, limit=limit)

    def columns(self, schema: str, table: str) -> list[ColumnInfo]:
        return []

    def relationships(self, schema: str | None = None) -> list[Relationship]:
        return []

    def run_readonly(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        limit: int,
        timeout_s: int,
        trusted: bool = False,
    ) -> pl.DataFrame:
        self.calls.append((sql, limit, timeout_s, trusted))
        if self._raise_timeout:
            raise TimeoutError("statement timeout")
        return self._df

    def close(self) -> None:
        pass


def _principal(role: Role = Role.ANALYST, workspace_id: str | None = "ws-1") -> Principal:
    return Principal(
        user_id=f"user-{role.value}",
        email=f"{role.value}@example.com",
        workspace_id=workspace_id,
        roles=[role],
    )


def _profile(dataset_id: str = "ds-1", version_id: str = "v1") -> TableProfile:
    return TableProfile(
        dataset_id=dataset_id,
        version_id=version_id,
        row_count=100,
        columns=[
            ColumnProfile(
                name="email",
                data_type="utf8",
                row_count=100,
                null_count=5,
                blank_count=1,
                placeholder_count=2,
                distinct_count=90,
            ),
            ColumnProfile(
                name="age",
                data_type="int64",
                row_count=100,
                null_count=0,
                mean=35.5,
                median=34.0,
                histogram=[HistogramBin(lower=0.0, upper=50.0, count=80)],
            ),
        ],
    )


def _assessment(
    dataset_id: str = "ds-1", version_id: str = "v1", overall: float = 90.0
) -> Assessment:
    return Assessment(
        assessment_id="ass-1",
        dataset_id=dataset_id,
        version_id=version_id,
        results=[
            RuleResult(
                rule_id="r1",
                status=CheckStatus.FAILED,
                checked_rows=100,
                violations=5,
                violation_pct=5.0,
            ),
            RuleResult(
                rule_id="r2",
                status=CheckStatus.PASSED,
                checked_rows=100,
                violations=0,
                violation_pct=0.0,
            ),
        ],
        score=QualityScore(
            overall=overall,
            label="Healthy",
            dimensions=[
                DimensionScore(dimension=Dimension.COMPLETENESS, score=95.0, rules_evaluated=1),
                DimensionScore(dimension=Dimension.VALIDITY, score=85.0, rules_evaluated=1),
            ],
        ),
    )


def _make_service(
    repo: Any = None,
) -> tuple[InsightsService, FakeAuditLog, FixedClock]:
    clock = FixedClock(datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC))
    audit = FakeAuditLog()
    svc = InsightsService(
        repo=repo or InMemoryInsightsRepo(),
        authorizer=FakeAuthorizer(),
        audit_log=audit,
        clock=clock,
        pdf_backend=lambda html, fetcher: b"%PDF-1.4\n%ok",
    )
    return svc, audit, clock


def test_capture_snapshot_immutability_and_missing_prerequisites() -> None:
    svc, audit, _ = _make_service()
    analyst = _principal(Role.ANALYST)

    with pytest.raises(AppError) as missing_both:
        svc.capture_snapshot(analyst, dataset_id="ds-1", version_id="v1", label="v1")
    assert missing_both.value.code == ErrorCode.VALIDATION_ERROR
    assert "profiling" in missing_both.value.message.lower()
    assert "assessment" in missing_both.value.message.lower()

    with pytest.raises(AppError) as missing_prof:
        svc.capture_snapshot(
            analyst, dataset_id="ds-1", version_id="v1", label="v1", assessment=_assessment()
        )
    assert "profiling" in missing_prof.value.message.lower()

    with pytest.raises(AppError) as missing_ass:
        svc.capture_snapshot(
            analyst, dataset_id="ds-1", version_id="v1", label="v1", profile=_profile()
        )
    assert "assessment" in missing_ass.value.message.lower()

    snap = svc.capture_snapshot(
        analyst,
        dataset_id="ds-1",
        version_id="v1",
        label="v1",
        profile=_profile(),
        assessment=_assessment(),
    )
    assert snap.metrics["quality.overall"] == 90.0
    assert snap.metrics["table.row_count"] == 100.0
    assert snap.metrics["rules.failed"] == 1.0
    assert "age" in snap.histograms
    assert audit.events[-1].action == "snapshot.captured"

    # Immutable: second capture for same version_id fails with CONFLICT
    with pytest.raises(AppError) as dup:
        svc.capture_snapshot(
            analyst,
            dataset_id="ds-1",
            version_id="v1",
            label="v1",
            profile=_profile(),
            assessment=_assessment(),
        )
    assert dup.value.code == ErrorCode.CONFLICT


def test_saved_metric_sql_guard_and_execution_edge_cases() -> None:
    svc, _, _ = _make_service()
    analyst = _principal(Role.ANALYST)

    # SQLGuard rejections
    for bad_sql in [
        "",
        "SELECT 1; DROP TABLE users",
        "WITH d AS (DELETE FROM users RETURNING *) SELECT 1",
        "SELECT 1 INTO backup_table",
        "DELETE FROM users",
        "SELECT (((",
    ]:
        with pytest.raises(AppError) as exc_info:
            prepare_saved_metric_sql(bad_sql)
        assert exc_info.value.code == ErrorCode.SQL_NOT_ALLOWED

    # Semicolons inside string literals are allowed
    safe = prepare_saved_metric_sql(
        "SELECT COUNT(*) FROM {{relation}} WHERE note != ';'", relation="public.orders"
    )
    assert '"public"."orders"' in safe
    assert quote_relation("orders") == '"orders"'

    # Execution edge cases
    for bad_df in [
        pl.DataFrame({"c": []}),  # 0 rows
        pl.DataFrame({"c": [1, 2]}),  # >1 rows
        pl.DataFrame({"c1": [1], "c2": [2]}),  # >1 columns
        pl.DataFrame({"c": [None]}),  # NULL
        pl.DataFrame({"c": ["not_a_number"]}),  # non-numeric
        pl.DataFrame({"c": [True]}),  # bool rejected
        pl.DataFrame({"c": [float("nan")]}),  # NaN rejected
    ]:
        conn = _FakeConnector(bad_df)
        with pytest.raises(AppError) as exc_info:
            svc.evaluate_saved_metric_sql("SELECT 1", connector=conn)
        assert exc_info.value.code == ErrorCode.VALIDATION_ERROR
        assert conn.calls[-1][3] is False  # trusted=False

    # Timeout
    timeout_conn = _FakeConnector(raise_timeout=True)
    with pytest.raises(AppError) as timeout_exc:
        svc.evaluate_saved_metric_sql("SELECT 1", connector=timeout_conn)
    assert timeout_exc.value.code == ErrorCode.QUERY_TIMEOUT

    # Valid saved metric evaluated during snapshot capture
    svc.create_saved_metric(
        analyst,
        dataset_id="ds-1",
        name="active_orders",
        sql="SELECT COUNT(*) FROM {{relation}}",
        unit="rows",
        direction=MetricDirection.HIGHER_IS_BETTER,
    )
    ok_conn = _FakeConnector(pl.DataFrame({"cnt": [77]}))
    snap = svc.capture_snapshot(
        analyst,
        dataset_id="ds-1",
        version_id="v1",
        label="v1",
        profile=_profile(),
        assessment=_assessment(),
        connector=ok_conn,
        relation="public.orders",
    )
    assert snap.metrics["saved.active_orders"] == 77.0


def test_permissions_audit_and_workspace_isolation() -> None:
    svc, audit, _ = _make_service()
    analyst = _principal(Role.ANALYST, "ws-1")
    steward = _principal(Role.DATA_STEWARD, "ws-1")
    viewer = _principal(Role.VIEWER, "ws-1")
    other_ws_steward = _principal(Role.DATA_STEWARD, "ws-2")

    svc.capture_snapshot(
        analyst,
        dataset_id="ds-1",
        version_id="v1",
        label="v1",
        profile=_profile(),
        assessment=_assessment(),
    )
    report = svc.generate_report(analyst, version_id="v1")
    assert any(e.action == "report.generated" for e in audit.events)

    # Viewer cannot compare, generate, or export rows
    with pytest.raises(AppError) as exc_cmp:
        svc.compare(viewer, baseline_version_id="v1", current_version_id="v1")
    assert exc_cmp.value.code == ErrorCode.FORBIDDEN

    with pytest.raises(AppError) as exc_gen:
        svc.generate_report(viewer, version_id="v1")
    assert exc_gen.value.code == ErrorCode.FORBIDDEN

    # Analyst cannot export row-level remediation CSV (requires report:export_rows)
    with pytest.raises(AppError) as exc_exp:
        svc.export_report(analyst, report.report_id, ReportFormat.REMEDIATION_CSV)
    assert exc_exp.value.code == ErrorCode.FORBIDDEN

    # Steward CAN export row-level remediation CSV and it records audit event
    csv_bytes, media = svc.export_report(steward, report.report_id, ReportFormat.REMEDIATION_CSV)
    assert media == "text/csv; charset=utf-8"
    assert b"plan_id,fix_type" in csv_bytes
    assert audit.events[-1].action == "report.exported"
    assert audit.events[-1].detail["format"] == "remediation_csv"

    # Foreign workspace gets 404 NOT_FOUND (not 403)
    with pytest.raises(AppError) as exc_404:
        svc.get_report(other_ws_steward, report.report_id)
    assert exc_404.value.code == ErrorCode.NOT_FOUND


def test_sqlalchemy_repo_roundtrip() -> None:
    engine = create_metadata_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    repo = SqlAlchemyInsightsRepo(create_session_factory(engine))
    svc, _, _ = _make_service(repo=repo)
    steward = _principal(Role.DATA_STEWARD, "ws-1")

    metric = svc.create_saved_metric(
        steward,
        dataset_id="ds-1",
        name="high_value_orders",
        sql="SELECT COUNT(*) FROM {{relation}}",
        unit="rows",
    )
    assert svc.get_saved_metric(steward, metric.metric_id).name == "high_value_orders"
    updated = svc.update_saved_metric(steward, metric.metric_id, description="Updated")
    assert updated.description == "Updated"

    conn = _FakeConnector(pl.DataFrame({"cnt": [15]}))
    snap = svc.capture_snapshot(
        steward,
        dataset_id="ds-1",
        version_id="v1",
        label="v1",
        profile=_profile(),
        assessment=_assessment(),
        connector=conn,
        relation="public.orders",
    )
    assert svc.get_snapshot(steward, "v1").metrics["saved.high_value_orders"] == 15.0
    assert len(svc.list_snapshots(steward, "ds-1")) == 1

    report = svc.generate_report(steward, version_id=snap.version_id)
    loaded = svc.get_report(steward, report.report_id)
    assert loaded.content_hash == report.content_hash

    svc.delete_saved_metric(steward, metric.metric_id)
    assert svc.list_saved_metrics(steward, "ds-1") == []
