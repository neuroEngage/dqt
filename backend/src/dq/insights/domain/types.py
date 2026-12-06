"""Pure domain models for the insights module (no IO, no DB, no HTTP)."""

from __future__ import annotations

from datetime import UTC
from enum import StrEnum
from typing import Any

from pydantic import Field

from dq.contracts.enums import Dimension, FixState, IssueStatus, Severity
from dq.contracts.models import (
    DTO,
    AuditEvent,
    BeforeAfterRow,
    ComparisonResult,
    Id,
    QualityScore,
)


class MetricDirection(StrEnum):
    """Optimization direction for a metric."""

    HIGHER_IS_BETTER = "higher_is_better"
    LOWER_IS_BETTER = "lower_is_better"
    NEUTRAL = "neutral"


class ReportFormat(StrEnum):
    """Supported report export formats."""

    HTML = "html"
    PDF = "pdf"
    ISSUES_CSV = "issues_csv"
    REMEDIATION_CSV = "remediation_csv"


class HistogramOverlayBin(DTO):
    """Aligned histogram bin comparing baseline and current counts."""

    lower: float | None = None
    upper: float | None = None
    label: str | None = None
    baseline_count: int = 0
    current_count: int = 0
    delta: int = 0


class HistogramOverlay(DTO):
    """Aligned histogram overlay for one column across two versions."""

    column: str
    bins: list[HistogramOverlayBin] = Field(default_factory=list)


class ComparisonOutput(DTO):
    """Full comparison result including percent changes and histogram overlays."""

    result: ComparisonResult
    percent_changes: dict[str, float | None] = Field(default_factory=dict)
    histograms: dict[str, HistogramOverlay] = Field(default_factory=dict)
    summary_text: str = ""


class SavedMetricSpec(DTO):
    """Saved SQL metric definition."""

    metric_id: Id
    workspace_id: Id
    dataset_id: Id
    name: str
    sql: str
    unit: str = ""
    direction: MetricDirection = MetricDirection.NEUTRAL
    description: str = ""


class IssueRegisterEntry(DTO):
    """One row in the report issue register."""

    issue_id: Id
    rule_code: str
    column: str | None = None
    severity: Severity
    status: IssueStatus
    affected_rows: int
    summary: str


class RemediationSummary(DTO):
    """Summary of one fix plan with before/after samples."""

    plan_id: Id
    state: FixState
    reason: str = ""
    requested_by: Id
    approved_by: Id | None = None
    steps_summary: list[str] = Field(default_factory=list)
    sample: list[BeforeAfterRow] = Field(default_factory=list)


class RowRemediationLogEntry(DTO):
    """Row-level remediation log entry for CSV export."""

    plan_id: Id
    fix_type: str
    column: str | None = None
    row_key: dict[str, Any] = Field(default_factory=dict)
    before: Any = None
    after: Any = None


class ReportSection(DTO):
    """Named report section with deterministic text and structured items."""

    key: str
    title: str
    summary: str
    items: list[dict[str, Any]] = Field(default_factory=list)


class ReportDimensionSummary(DTO):
    """Formatted dimension score for report display."""

    dimension: Dimension
    score: float
    rules_evaluated: int


class ReportAuditEntry(DTO):
    """UTC-formatted audit event entry for the report."""

    event_id: Id
    at_iso: str
    actor_id: Id | None = None
    action: str
    target_type: str
    target_id: Id | None = None


class ReportModel(DTO):
    """Deterministic, immutable report model ready for rendering."""

    report_id: Id
    workspace_id: Id
    dataset_id: Id
    version_id: Id
    version_label: str
    baseline_version_id: Id | None = None
    generated_at_iso: str
    executive_summary: str
    overall_score: float | None = None
    overall_label: str = ""
    dimensions: list[ReportDimensionSummary] = Field(default_factory=list)
    sections: list[ReportSection] = Field(default_factory=list)
    comparison: ComparisonOutput | None = None
    issues: list[IssueRegisterEntry] = Field(default_factory=list)
    pdf_issues: list[IssueRegisterEntry] = Field(default_factory=list)
    total_issues_count: int = 0
    issues_truncated_for_pdf: bool = False
    remediations: list[RemediationSummary] = Field(default_factory=list)
    row_remediation_log: list[RowRemediationLogEntry] = Field(default_factory=list)
    audit_trail: list[ReportAuditEntry] = Field(default_factory=list)
    content_hash: str = ""


def format_quality_summary(quality: QualityScore | None) -> str:
    """Format quality score into a consistent deterministic string."""
    if quality is None:
        return "Quality score unavailable."
    return f"Overall quality score: {quality.overall:.2f} ({quality.label})."


def to_audit_entries(events: list[AuditEvent]) -> list[ReportAuditEntry]:
    """Convert contract AuditEvents into UTC ISO-8601 report audit entries."""
    entries: list[ReportAuditEntry] = []
    for ev in sorted(events, key=lambda e: (e.at.astimezone(UTC), e.event_id)):
        at_utc = ev.at.replace(tzinfo=UTC) if ev.at.tzinfo is None else ev.at.astimezone(UTC)
        entries.append(
            ReportAuditEntry(
                event_id=ev.event_id,
                at_iso=at_utc.isoformat().replace("+00:00", "Z"),
                actor_id=ev.actor_id,
                action=ev.action,
                target_type=ev.target_type,
                target_id=ev.target_id,
            )
        )
    return entries
