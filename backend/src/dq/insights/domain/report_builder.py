"""Pure deterministic report model builder (T6.4)."""

from __future__ import annotations

from datetime import UTC, datetime

from dq.contracts.enums import IssueStatus, Severity
from dq.contracts.models import (
    AuditEvent,
    FixPlan,
    FixPreview,
    Id,
    Issue,
    VersionSnapshot,
)
from dq.insights.domain.compare import round_metric
from dq.insights.domain.types import (
    ComparisonOutput,
    IssueRegisterEntry,
    RemediationSummary,
    ReportDimensionSummary,
    ReportModel,
    ReportSection,
    RowRemediationLogEntry,
    to_audit_entries,
)
from dq.platform.hashing import sha256_canonical

PDF_ISSUE_LIMIT = 50

_SEVERITY_ORDER: dict[Severity, int] = {
    Severity.CRITICAL: 0,
    Severity.HIGH: 1,
    Severity.MEDIUM: 2,
    Severity.LOW: 3,
}


def _to_utc_iso(dt: datetime) -> str:
    at_utc = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return at_utc.isoformat().replace("+00:00", "Z")


def _summarize_comparison(comparison: ComparisonOutput) -> str:
    score_delta = next(
        (d for d in comparison.result.deltas if d.metric == "quality.overall"),
        None,
    )
    if score_delta is None or score_delta.delta is None:
        return comparison.summary_text
    if score_delta.delta == 0.0:
        return "Overall quality score showed no change versus baseline."
    sign = "+" if score_delta.delta > 0 else ""
    return f"Overall quality score changed by {sign}{score_delta.delta:.2f} pp versus baseline."


def _build_executive_summary(
    snapshot: VersionSnapshot,
    issues: list[IssueRegisterEntry],
    remediations: list[RemediationSummary],
    comparison: ComparisonOutput | None,
) -> str:
    parts: list[str] = []
    if snapshot.quality is not None:
        parts.append(
            f"Version {snapshot.label} achieved an overall quality score of "
            f"{round_metric(snapshot.quality.overall):.2f} ({snapshot.quality.label})."
        )
    else:
        parts.append(f"Version {snapshot.label} quality score is unavailable.")

    row_count = snapshot.metrics.get("table.row_count")
    col_count = snapshot.metrics.get("table.column_count")
    if row_count is not None and col_count is not None:
        parts.append(f"Dataset contains {int(row_count)} rows across {int(col_count)} columns.")

    total_issues = len(issues)
    if total_issues == 0:
        parts.append("No quality issues were detected.")
    else:
        resolved_count = sum(1 for i in issues if i.status == IssueStatus.RESOLVED)
        open_count = sum(1 for i in issues if i.status == IssueStatus.OPEN)
        if resolved_count == total_issues:
            parts.append(f"All {total_issues} issues have been resolved.")
        else:
            parts.append(
                f"{total_issues} issues recorded ({open_count} open, {resolved_count} resolved)."
            )

    if comparison is not None:
        parts.append(_summarize_comparison(comparison))

    if remediations:
        parts.append(f"{len(remediations)} remediation plan(s) included.")

    return " ".join(parts)


def build_report_model(
    *,
    report_id: Id,
    workspace_id: Id,
    dataset_id: Id,
    snapshot: VersionSnapshot,
    generated_at: datetime,
    issues: list[Issue] | None = None,
    remediations: list[tuple[FixPlan, FixPreview | None]] | None = None,
    comparison: ComparisonOutput | None = None,
    audit_events: list[AuditEvent] | None = None,
) -> ReportModel:
    """Build a deterministic ReportModel from snapshot, issues, fixes, comparison, and audit trail.

    - Pure function: no DB, no IO, no LLM, no wall-clock access.
    - Dates formatted in UTC ISO-8601.
    - Issue register sorted deterministically; ``pdf_issues`` capped at top 50 while ``issues``
      retains all entries for CSV export.
    - Content hash computed canonically over the complete report payload.
    """
    generated_at_iso = _to_utc_iso(generated_at)

    raw_issues = issues or []
    sorted_issues = sorted(
        raw_issues,
        key=lambda i: (_SEVERITY_ORDER.get(i.severity, 99), -i.affected_rows, i.issue_id),
    )
    issue_entries = [
        IssueRegisterEntry(
            issue_id=i.issue_id,
            rule_code=i.rule_code,
            column=i.column,
            severity=i.severity,
            status=i.status,
            affected_rows=i.affected_rows,
            summary=i.summary,
        )
        for i in sorted_issues
    ]
    pdf_issues = issue_entries[:PDF_ISSUE_LIMIT]
    truncated = len(issue_entries) > PDF_ISSUE_LIMIT

    remediation_summaries: list[RemediationSummary] = []
    row_log: list[RowRemediationLogEntry] = []
    for plan, preview in sorted(remediations or [], key=lambda pair: pair[0].plan_id):
        steps_summary = [f"{step.fix_type}({step.column or '*'})" for step in plan.recipe.steps]
        sample = list(preview.sample) if preview is not None else []
        remediation_summaries.append(
            RemediationSummary(
                plan_id=plan.plan_id,
                state=plan.state,
                reason=plan.reason,
                requested_by=plan.requested_by,
                approved_by=plan.approved_by,
                steps_summary=steps_summary,
                sample=sample,
            )
        )
        primary_step = plan.recipe.steps[0] if plan.recipe.steps else None
        for row in sample:
            row_log.append(
                RowRemediationLogEntry(
                    plan_id=plan.plan_id,
                    fix_type=primary_step.fix_type if primary_step else "unknown",
                    column=primary_step.column if primary_step else None,
                    row_key=row.key,
                    before=row.before,
                    after=row.after,
                )
            )

    dimensions: list[ReportDimensionSummary] = []
    overall_score: float | None = None
    overall_label = ""
    if snapshot.quality is not None:
        overall_score = round_metric(snapshot.quality.overall)
        overall_label = snapshot.quality.label
        dimensions = [
            ReportDimensionSummary(
                dimension=d.dimension,
                score=round_metric(d.score),
                rules_evaluated=d.rules_evaluated,
            )
            for d in sorted(snapshot.quality.dimensions, key=lambda d: d.dimension.value)
        ]

    audit_entries = to_audit_entries(audit_events or [])
    exec_summary = _build_executive_summary(
        snapshot, issue_entries, remediation_summaries, comparison
    )

    sections: list[ReportSection] = [
        ReportSection(
            key="executive_summary",
            title="Executive Summary",
            summary=exec_summary,
        ),
        ReportSection(
            key="quality_dimensions",
            title="Quality Dimensions",
            summary=(
                f"Overall {overall_score:.2f} ({overall_label})."
                if overall_score is not None
                else "No quality dimensions recorded."
            ),
            items=[d.model_dump(mode="json") for d in dimensions],
        ),
        ReportSection(
            key="issue_register",
            title="Issue Register",
            summary=(
                f"Showing top {len(pdf_issues)} of {len(issue_entries)} issues."
                if truncated
                else f"{len(issue_entries)} issue(s) recorded."
            ),
            items=[i.model_dump(mode="json") for i in pdf_issues],
        ),
        ReportSection(
            key="remediations",
            title="Remediations",
            summary=f"{len(remediation_summaries)} remediation plan(s).",
            items=[r.model_dump(mode="json") for r in remediation_summaries],
        ),
        ReportSection(
            key="audit_trail",
            title="Audit Trail",
            summary=f"{len(audit_entries)} audit event(s).",
            items=[a.model_dump(mode="json") for a in audit_entries],
        ),
    ]
    if comparison is not None:
        sections.insert(
            2,
            ReportSection(
                key="comparison",
                title="Version Comparison",
                summary=comparison.summary_text,
                items=[d.model_dump(mode="json") for d in comparison.result.deltas],
            ),
        )

    draft = ReportModel(
        report_id=report_id,
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        version_id=snapshot.version_id,
        version_label=snapshot.label,
        baseline_version_id=comparison.result.baseline_version_id if comparison else None,
        generated_at_iso=generated_at_iso,
        executive_summary=exec_summary,
        overall_score=overall_score,
        overall_label=overall_label,
        dimensions=dimensions,
        sections=sections,
        comparison=comparison,
        issues=issue_entries,
        pdf_issues=pdf_issues,
        total_issues_count=len(issue_entries),
        issues_truncated_for_pdf=truncated,
        remediations=remediation_summaries,
        row_remediation_log=row_log,
        audit_trail=audit_entries,
        content_hash="",
    )
    content_hash = sha256_canonical(draft.model_dump(mode="json", exclude={"content_hash"}))
    return draft.model_copy(update={"content_hash": content_hash})
