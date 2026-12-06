"""Unit tests for the pure deterministic report builder (T6.4)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from dq.contracts.enums import Dimension, FixState, IssueStatus, Severity
from dq.contracts.models import (
    AuditEvent,
    BeforeAfterRow,
    DimensionScore,
    FixPlan,
    FixPreview,
    Issue,
    QualityScore,
    Recipe,
    RecipeStep,
    VersionSnapshot,
)
from dq.insights.adapters.renderers import render_html
from dq.insights.domain.compare import compare_snapshots
from dq.insights.domain.report_builder import PDF_ISSUE_LIMIT, build_report_model

pytestmark = pytest.mark.unit


def _snapshot(overall: float = 88.5) -> VersionSnapshot:
    return VersionSnapshot(
        version_id="ver-2",
        parent_version_id="ver-1",
        label="v2",
        metrics={"table.row_count": 100.0, "table.column_count": 4.0, "quality.overall": overall},
        quality=QualityScore(
            overall=overall,
            label="Healthy",
            dimensions=[
                DimensionScore(dimension=Dimension.COMPLETENESS, score=90.0, rules_evaluated=2),
                DimensionScore(dimension=Dimension.VALIDITY, score=87.0, rules_evaluated=2),
            ],
        ),
    )


def test_report_zero_issues() -> None:
    report = build_report_model(
        report_id="rep-1",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=_snapshot(),
        generated_at=datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC),
        issues=[],
    )
    assert "No quality issues were detected." in report.executive_summary
    assert report.total_issues_count == 0
    assert report.issues == []
    assert report.pdf_issues == []
    assert report.issues_truncated_for_pdf is False


def test_report_all_issues_resolved() -> None:
    issues = [
        Issue(
            issue_id="iss-1",
            assessment_id="ass-1",
            rule_id="r1",
            rule_code="NOT_NULL_01",
            column="email",
            severity=Severity.HIGH,
            status=IssueStatus.RESOLVED,
            affected_rows=12,
            summary="Null emails",
        )
    ]
    report = build_report_model(
        report_id="rep-1",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=_snapshot(),
        generated_at=datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC),
        issues=issues,
    )
    assert "All 1 issues have been resolved." in report.executive_summary


def test_report_10000_issues_pdf_capped_at_50_csv_has_all() -> None:
    issues = [
        Issue(
            issue_id=f"iss-{i:05d}",
            assessment_id="ass-1",
            rule_id="r1",
            rule_code="FORMAT_01",
            column="col_a",
            severity=Severity.LOW if i % 2 else Severity.CRITICAL,
            status=IssueStatus.OPEN,
            affected_rows=i,
            summary=f"Issue {i}",
        )
        for i in range(10_000)
    ]
    report = build_report_model(
        report_id="rep-big",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=_snapshot(),
        generated_at=datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC),
        issues=issues,
    )
    assert report.total_issues_count == 10_000
    assert len(report.issues) == 10_000
    assert len(report.pdf_issues) == PDF_ISSUE_LIMIT == 50
    assert report.issues_truncated_for_pdf is True
    # Highest severity & affected_rows sorted first
    assert report.pdf_issues[0].severity == Severity.CRITICAL
    assert report.pdf_issues[0].affected_rows == 9998


def test_deterministic_content_hash_byte_identical_html_and_utc_dates() -> None:
    base = VersionSnapshot(
        version_id="ver-1",
        label="v1",
        metrics={"table.row_count": 100.0, "table.column_count": 4.0, "quality.overall": 80.0},
        quality=QualityScore(overall=80.0, label="Needs attention", dimensions=[]),
    )
    curr = _snapshot(overall=88.5)
    comp = compare_snapshots(base, curr)
    plan = FixPlan(
        plan_id="plan-1",
        dataset_id="ds-1",
        base_version_id="ver-1",
        recipe=Recipe(
            steps=[RecipeStep(step_id="s1", fix_type="mask_email", column="email", params={})],
            recipe_hash="abc",
        ),
        state=FixState.APPLIED,
        reason="Mask PII",
        requested_by="u1",
        approved_by="u2",
    )
    preview = FixPreview(
        affected_rows=1,
        sample=[BeforeAfterRow(key={"id": 1}, before="a***@example.com", after="***@example.com")],
    )
    events = [
        AuditEvent(
            event_id="ev-1",
            at=datetime(2026, 3, 1, 10, 30, 0),  # naive -> normalized to UTC
            actor_id="u1",
            workspace_id="ws-1",
            action="fix.applied",
            target_type="fix_plan",
            target_id="plan-1",
        )
    ]
    ts = datetime(2026, 3, 1, 12, 0, 0, tzinfo=UTC)

    r1 = build_report_model(
        report_id="rep-det",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=curr,
        generated_at=ts,
        remediations=[(plan, preview)],
        comparison=comp,
        audit_events=events,
    )
    r2 = build_report_model(
        report_id="rep-det",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=curr,
        generated_at=ts,
        remediations=[(plan, preview)],
        comparison=comp,
        audit_events=events,
    )

    assert r1.content_hash == r2.content_hash
    assert len(r1.content_hash) == 64
    assert r1.generated_at_iso == "2026-03-01T12:00:00Z"
    assert r1.audit_trail[0].at_iso == "2026-03-01T10:30:00Z"
    assert r1.row_remediation_log[0].before == "a***@example.com"
    assert render_html(r1) == render_html(r2)
