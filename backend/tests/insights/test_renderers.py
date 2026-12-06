"""Unit tests for HTML, PDF, and CSV renderers (T6.5)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from dq.contracts.enums import ErrorCode, FixState, IssueStatus, Severity
from dq.contracts.models import (
    BeforeAfterRow,
    FixPlan,
    FixPreview,
    Issue,
    QualityScore,
    Recipe,
    RecipeStep,
    VersionSnapshot,
)
from dq.insights.adapters.renderers import (
    deny_remote_url_fetcher,
    render_html,
    render_issues_csv,
    render_pdf,
    render_remediation_log_csv,
    sanitize_csv_cell,
)
from dq.insights.domain.report_builder import build_report_model
from dq.platform.errors import AppError

pytestmark = pytest.mark.unit


def _make_report(issues: list[Issue] | None = None) -> object:
    snap = VersionSnapshot(
        version_id="v1",
        label="v1 <script>alert(1)</script> & 🚀 مرحبا",
        metrics={"table.row_count": 10.0, "table.column_count": 2.0, "quality.overall": 90.0},
        quality=QualityScore(overall=90.0, label="Healthy", dimensions=[]),
    )
    plan = FixPlan(
        plan_id="plan-1",
        dataset_id="ds-1",
        base_version_id="v1",
        recipe=Recipe(steps=[RecipeStep(step_id="s1", fix_type="fill_null", column="=cmd()")]),
        state=FixState.APPLIED,
        reason="Fix",
        requested_by="u1",
    )
    preview = FixPreview(
        affected_rows=1,
        sample=[BeforeAfterRow(key={"id": 1}, before="@SUM(A1)", after="***@example.com")],
    )
    return build_report_model(
        report_id="rep-1",
        workspace_id="ws-1",
        dataset_id="ds-1",
        snapshot=snap,
        generated_at=datetime(2026, 3, 1, 0, 0, 0, tzinfo=UTC),
        issues=issues or [],
        remediations=[(plan, preview)],
    )


def test_html_xss_escaping_emoji_rtl_and_no_remote_assets() -> None:
    issues = [
        Issue(
            issue_id="iss-1",
            assessment_id="ass-1",
            rule_id="r1",
            rule_code="XSS_TEST",
            column="<script>alert('xss')</script> & 🚀",
            severity=Severity.HIGH,
            status=IssueStatus.OPEN,
            affected_rows=3,
            summary="مرحبا بالعالم & <img src=x onerror=alert(1)>",
        )
    ]
    report = _make_report(issues)
    html = render_html(report)  # type: ignore[arg-type]

    assert "<script>alert" not in html
    assert "&lt;script&gt;alert" in html
    assert "&amp;" in html
    assert "🚀" in html
    assert "مرحبا بالعالم" in html
    assert "http://" not in html
    assert "https://" not in html


def test_csv_formula_injection_protection() -> None:
    assert sanitize_csv_cell("=SUM(A1)") == "'=SUM(A1)"
    assert sanitize_csv_cell("+1+1") == "'+1+1"
    assert sanitize_csv_cell("-2+3") == "'-2+3"
    assert sanitize_csv_cell("@SUM(A1)") == "'@SUM(A1)"
    assert sanitize_csv_cell("\tcmd") == "'\tcmd"
    assert sanitize_csv_cell("\rcmd") == "'\rcmd"
    assert sanitize_csv_cell("normal_value") == "normal_value"
    assert sanitize_csv_cell(None) == ""


def test_csv_exports_all_issues_and_remediation_log() -> None:
    issues = [
        Issue(
            issue_id=f"iss-{i:04d}",
            assessment_id="ass-1",
            rule_id="r1",
            rule_code="R1",
            column="=evil_col",
            severity=Severity.MEDIUM,
            status=IssueStatus.OPEN,
            affected_rows=1,
            summary="+formula",
        )
        for i in range(120)
    ]
    report = _make_report(issues)

    issues_csv = render_issues_csv(report)  # type: ignore[arg-type]
    lines = [line for line in issues_csv.splitlines() if line]
    assert len(lines) == 121  # header + all 120 issues (not capped at 50)
    assert "'=evil_col" in issues_csv
    assert "'+formula" in issues_csv

    rem_csv = render_remediation_log_csv(report)  # type: ignore[arg-type]
    assert "'=cmd()" in rem_csv
    assert "'@SUM(A1)" in rem_csv
    assert "***@example.com" in rem_csv  # masked value stays masked


def test_pdf_remote_fetcher_blocked_and_backend_invoked() -> None:
    with pytest.raises(ValueError, match="Remote asset fetching is disabled"):
        deny_remote_url_fetcher("https://evil.example.com/font.woff2")

    report = _make_report()
    captured: dict[str, object] = {}

    def fake_pdf_backend(html: str, url_fetcher: object) -> bytes:
        captured["html"] = html
        captured["url_fetcher"] = url_fetcher
        return b"%PDF-1.4\n%fake"

    pdf_bytes = render_pdf(report, pdf_backend=fake_pdf_backend)  # type: ignore[arg-type]
    assert pdf_bytes.startswith(b"%PDF-1.4")
    assert captured["url_fetcher"] is deny_remote_url_fetcher


def test_pdf_missing_gtk_raises_clean_app_error() -> None:
    report = _make_report()
    try:
        pdf = render_pdf(report)  # type: ignore[arg-type]
        assert pdf.startswith(b"%PDF")
    except AppError as exc:
        assert exc.code == ErrorCode.INTERNAL
        assert "WeasyPrint" in exc.message
