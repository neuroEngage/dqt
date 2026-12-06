"""Insights application service: snapshots, saved metrics, comparisons, and reports."""

from __future__ import annotations

import math
from typing import Any

from dq.contracts.enums import CheckStatus, Environment, ErrorCode, Permission
from dq.contracts.models import (
    Assessment,
    AuditEvent,
    FixPlan,
    FixPreview,
    HistogramBin,
    Id,
    Issue,
    Principal,
    TableProfile,
    VersionSnapshot,
)
from dq.contracts.ports import AuditLog, Authorizer, Clock, SourceConnector
from dq.insights.adapters.renderers import (
    PdfBackend,
    render_html,
    render_issues_csv,
    render_pdf,
    render_remediation_log_csv,
)
from dq.insights.adapters.repo import InsightsRepo, StoredSnapshot
from dq.insights.domain.compare import compare_snapshots, round_metric
from dq.insights.domain.report_builder import build_report_model
from dq.insights.domain.sql_guard import prepare_saved_metric_sql
from dq.insights.domain.types import (
    ComparisonOutput,
    MetricDirection,
    ReportFormat,
    ReportModel,
    SavedMetricSpec,
)
from dq.platform.errors import AppError, forbidden, not_found, validation_error
from dq.platform.ids import new_id

DEFAULT_METRIC_TIMEOUT_S = 10


def _require_workspace(principal: Principal) -> Id:
    if principal.workspace_id is None:
        raise forbidden("Workspace context is required")
    return principal.workspace_id


def _extract_snapshot_metrics(
    profile: TableProfile,
    assessment: Assessment,
    saved_values: dict[str, float],
) -> tuple[dict[str, float], dict[str, list[HistogramBin]]]:
    total_nulls = sum(c.null_count for c in profile.columns)
    total_blanks = sum(c.blank_count for c in profile.columns)
    total_placeholders = sum(c.placeholder_count for c in profile.columns)
    total_cells = profile.row_count * len(profile.columns)
    overall_null_pct = (100.0 * total_nulls / total_cells) if total_cells > 0 else 0.0

    metrics: dict[str, float] = {
        "table.row_count": float(profile.row_count),
        "table.column_count": float(len(profile.columns)),
        "table.total_nulls": float(total_nulls),
        "table.total_blanks": float(total_blanks),
        "table.total_placeholders": float(total_placeholders),
        "table.null_pct": round_metric(overall_null_pct),
    }

    histograms: dict[str, list[HistogramBin]] = {}
    for col in profile.columns:
        prefix = f"col.{col.name}"
        metrics[f"{prefix}.null_count"] = float(col.null_count)
        metrics[f"{prefix}.null_pct"] = round_metric(col.null_pct)
        metrics[f"{prefix}.blank_count"] = float(col.blank_count)
        metrics[f"{prefix}.placeholder_count"] = float(col.placeholder_count)
        if col.distinct_count is not None:
            metrics[f"{prefix}.distinct_count"] = float(col.distinct_count)
        if col.mean is not None:
            metrics[f"{prefix}.mean"] = round_metric(col.mean)
        if col.median is not None:
            metrics[f"{prefix}.median"] = round_metric(col.median)
        if col.histogram:
            histograms[col.name] = list(col.histogram)

    metrics["quality.overall"] = round_metric(assessment.score.overall)
    for dim in assessment.score.dimensions:
        metrics[f"quality.dimension.{dim.dimension.value}"] = round_metric(dim.score)

    total_checked = sum(r.checked_rows for r in assessment.results)
    total_violations = sum(r.violations for r in assessment.results)
    invalid_pct = (100.0 * total_violations / total_checked) if total_checked > 0 else 0.0
    metrics["rules.total"] = float(len(assessment.results))
    metrics["rules.passed"] = float(
        sum(1 for r in assessment.results if r.status == CheckStatus.PASSED)
    )
    metrics["rules.warning"] = float(
        sum(1 for r in assessment.results if r.status == CheckStatus.WARNING)
    )
    metrics["rules.failed"] = float(
        sum(1 for r in assessment.results if r.status == CheckStatus.FAILED)
    )
    metrics["rules.total_violations"] = float(total_violations)
    metrics["rules.invalid_pct"] = round_metric(invalid_pct)

    for name, val in saved_values.items():
        metrics[f"saved.{name}"] = round_metric(val)

    return metrics, histograms


class InsightsService:
    """Application service orchestrating snapshots, saved metrics, comparisons, and reports."""

    def __init__(
        self,
        *,
        repo: InsightsRepo,
        authorizer: Authorizer,
        audit_log: AuditLog,
        clock: Clock,
        pdf_backend: PdfBackend | None = None,
    ) -> None:
        self._repo = repo
        self._auth = authorizer
        self._audit = audit_log
        self._clock = clock
        self._pdf_backend = pdf_backend

    # ------------------------------------------------------------------ snapshots
    def capture_snapshot(
        self,
        principal: Principal,
        *,
        dataset_id: Id,
        version_id: Id,
        label: str,
        parent_version_id: Id | None = None,
        recipe_hash: str = "",
        profile: TableProfile | None = None,
        assessment: Assessment | None = None,
        connector: SourceConnector | None = None,
        relation: str | None = None,
        environment: Environment | None = None,
    ) -> VersionSnapshot:
        """Capture an immutable VersionSnapshot for ``version_id``."""
        self._auth.require(principal, Permission.REPORT_GENERATE, environment=environment)
        workspace_id = _require_workspace(principal)

        if profile is None and assessment is None:
            raise validation_error(
                f"Missing profile and assessment for version {version_id}; "
                "run profiling and quality assessment first",
                {"version_id": version_id, "missing": ["profile", "assessment"]},
            )
        if profile is None:
            raise validation_error(
                f"Missing profile for version {version_id}; run profiling first",
                {"version_id": version_id, "missing": ["profile"]},
            )
        if assessment is None:
            raise validation_error(
                f"Missing assessment for version {version_id}; run quality assessment first",
                {"version_id": version_id, "missing": ["assessment"]},
            )
        if profile.dataset_id != dataset_id or assessment.dataset_id != dataset_id:
            raise validation_error(
                "Profile and assessment must belong to the target dataset",
                {"dataset_id": dataset_id},
            )

        saved_metrics = self._repo.list_metrics(workspace_id, dataset_id)
        saved_values: dict[str, float] = {}
        if saved_metrics:
            if connector is None:
                raise validation_error(
                    "SourceConnector is required to evaluate saved metrics for snapshot",
                    {"dataset_id": dataset_id},
                )
            for metric in saved_metrics:
                saved_values[metric.name] = self.evaluate_saved_metric_sql(
                    metric.sql,
                    connector=connector,
                    relation=relation,
                )

        metrics, histograms = _extract_snapshot_metrics(profile, assessment, saved_values)
        now = self._clock.now()
        snapshot = VersionSnapshot(
            version_id=version_id,
            parent_version_id=parent_version_id,
            label=label,
            recipe_hash=recipe_hash,
            metrics=metrics,
            histograms=histograms,
            quality=assessment.score,
            captured_at=now,
        )
        stored = StoredSnapshot(
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            snapshot=snapshot,
        )
        self._repo.save_snapshot(stored)
        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="snapshot.captured",
            target_type="version_snapshot",
            target_id=version_id,
            detail={"dataset_id": dataset_id, "label": label},
        )
        return snapshot

    def get_snapshot(self, principal: Principal, version_id: Id) -> VersionSnapshot:
        """Retrieve a captured snapshot by version_id (404 if in another workspace)."""
        self._auth.require(principal, Permission.REPORT_READ)
        workspace_id = _require_workspace(principal)
        stored = self._repo.get_snapshot(workspace_id, version_id)
        if stored is None:
            raise not_found("VersionSnapshot", version_id)
        return stored.snapshot

    def list_snapshots(self, principal: Principal, dataset_id: Id) -> list[VersionSnapshot]:
        """List all snapshots for a dataset in the principal's workspace."""
        self._auth.require(principal, Permission.REPORT_READ)
        workspace_id = _require_workspace(principal)
        return [s.snapshot for s in self._repo.list_snapshots(workspace_id, dataset_id)]

    # -------------------------------------------------------------- saved metrics
    def create_saved_metric(
        self,
        principal: Principal,
        *,
        dataset_id: Id,
        name: str,
        sql: str,
        unit: str = "",
        direction: MetricDirection = MetricDirection.NEUTRAL,
        description: str = "",
    ) -> SavedMetricSpec:
        """Validate and persist a new saved SQL metric."""
        self._auth.require(principal, Permission.REPORT_GENERATE)
        workspace_id = _require_workspace(principal)
        if not name.strip():
            raise validation_error("Saved metric name must not be empty")
        prepare_saved_metric_sql(
            sql, relation="__relation_placeholder__" if "{{relation}}" in sql else None
        )

        spec = SavedMetricSpec(
            metric_id=new_id(),
            workspace_id=workspace_id,
            dataset_id=dataset_id,
            name=name.strip(),
            sql=sql.strip(),
            unit=unit,
            direction=direction,
            description=description,
        )
        created = self._repo.create_metric(spec)
        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="saved_metric.created",
            target_type="saved_metric",
            target_id=created.metric_id,
            detail={"dataset_id": dataset_id, "name": created.name},
        )
        return created

    def get_saved_metric(self, principal: Principal, metric_id: Id) -> SavedMetricSpec:
        """Get a saved metric by id (404 if in another workspace)."""
        self._auth.require(principal, Permission.REPORT_READ)
        workspace_id = _require_workspace(principal)
        metric = self._repo.get_metric(workspace_id, metric_id)
        if metric is None:
            raise not_found("SavedMetric", metric_id)
        return metric

    def list_saved_metrics(self, principal: Principal, dataset_id: Id) -> list[SavedMetricSpec]:
        """List saved metrics for a dataset."""
        self._auth.require(principal, Permission.REPORT_READ)
        workspace_id = _require_workspace(principal)
        return self._repo.list_metrics(workspace_id, dataset_id)

    def update_saved_metric(
        self,
        principal: Principal,
        metric_id: Id,
        *,
        name: str | None = None,
        sql: str | None = None,
        unit: str | None = None,
        direction: MetricDirection | None = None,
        description: str | None = None,
    ) -> SavedMetricSpec:
        """Update an existing saved metric."""
        self._auth.require(principal, Permission.REPORT_GENERATE)
        workspace_id = _require_workspace(principal)
        existing = self._repo.get_metric(workspace_id, metric_id)
        if existing is None:
            raise not_found("SavedMetric", metric_id)

        new_name = name.strip() if name is not None else existing.name
        if not new_name:
            raise validation_error("Saved metric name must not be empty")
        new_sql = sql.strip() if sql is not None else existing.sql
        prepare_saved_metric_sql(
            new_sql,
            relation="__relation_placeholder__" if "{{relation}}" in new_sql else None,
        )

        updated = existing.model_copy(
            update={
                "name": new_name,
                "sql": new_sql,
                "unit": unit if unit is not None else existing.unit,
                "direction": direction if direction is not None else existing.direction,
                "description": description if description is not None else existing.description,
            }
        )
        saved = self._repo.update_metric(updated)
        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="saved_metric.updated",
            target_type="saved_metric",
            target_id=metric_id,
            detail={"name": saved.name},
        )
        return saved

    def delete_saved_metric(self, principal: Principal, metric_id: Id) -> None:
        """Delete a saved metric (404 if not found or in another workspace)."""
        self._auth.require(principal, Permission.REPORT_GENERATE)
        workspace_id = _require_workspace(principal)
        deleted = self._repo.delete_metric(workspace_id, metric_id)
        if not deleted:
            raise not_found("SavedMetric", metric_id)
        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="saved_metric.deleted",
            target_type="saved_metric",
            target_id=metric_id,
            detail={},
        )

    def evaluate_saved_metric_sql(
        self,
        sql: str,
        *,
        connector: SourceConnector,
        relation: str | None = None,
        timeout_s: int = DEFAULT_METRIC_TIMEOUT_S,
    ) -> float:
        """Execute saved metric SQL via SourceConnector.run_readonly(trusted=False)."""
        prepared_sql = prepare_saved_metric_sql(sql, relation=relation)
        try:
            df = connector.run_readonly(
                prepared_sql,
                limit=2,
                timeout_s=timeout_s,
                trusted=False,
            )
        except TimeoutError as exc:
            raise AppError(
                ErrorCode.QUERY_TIMEOUT,
                f"Saved metric query timed out after {timeout_s}s",
                {"timeout_s": timeout_s},
            ) from exc

        if df.height == 0:
            raise validation_error("Saved metric query returned 0 rows (expected exactly 1)")
        if df.height > 1:
            raise validation_error("Saved metric query returned multiple rows (expected exactly 1)")
        if df.width != 1:
            raise validation_error(
                f"Saved metric query returned {df.width} columns (expected exactly 1)"
            )

        value = df.item(0, 0)
        if value is None:
            raise validation_error("Saved metric query returned NULL (expected a numeric value)")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise validation_error(
                f"Saved metric query returned non-numeric value of type {type(value).__name__}"
            )
        num = float(value)
        if math.isnan(num) or math.isinf(num):
            raise validation_error("Saved metric query returned a non-finite number")
        return num

    # ---------------------------------------------------------------- comparisons
    def compare(
        self,
        principal: Principal,
        *,
        baseline_version_id: Id,
        current_version_id: Id,
    ) -> ComparisonOutput:
        """Compare two captured VersionSnapshots."""
        self._auth.require(principal, Permission.COMPARE_RUN)
        workspace_id = _require_workspace(principal)

        baseline = self._repo.get_snapshot(workspace_id, baseline_version_id)
        if baseline is None:
            raise not_found("VersionSnapshot", baseline_version_id)
        current = self._repo.get_snapshot(workspace_id, current_version_id)
        if current is None:
            raise not_found("VersionSnapshot", current_version_id)

        metrics = self._repo.list_metrics(workspace_id, current.dataset_id)
        units = {f"saved.{m.name}": m.unit for m in metrics if m.unit}
        directions = {f"saved.{m.name}": m.direction for m in metrics}

        return compare_snapshots(
            baseline.snapshot,
            current.snapshot,
            baseline_dataset_id=baseline.dataset_id,
            current_dataset_id=current.dataset_id,
            metric_units=units,
            metric_directions=directions,
        )

    # -------------------------------------------------------------------- reports
    def generate_report(
        self,
        principal: Principal,
        *,
        version_id: Id,
        baseline_version_id: Id | None = None,
        issues: list[Issue] | None = None,
        remediations: list[tuple[FixPlan, FixPreview | None]] | None = None,
        audit_events: list[AuditEvent] | None = None,
        report_id: Id | None = None,
    ) -> ReportModel:
        """Build, persist, and audit a deterministic ReportModel."""
        self._auth.require(principal, Permission.REPORT_GENERATE)
        workspace_id = _require_workspace(principal)

        target = self._repo.get_snapshot(workspace_id, version_id)
        if target is None:
            raise not_found("VersionSnapshot", version_id)

        comparison: ComparisonOutput | None = None
        if baseline_version_id is not None:
            baseline = self._repo.get_snapshot(workspace_id, baseline_version_id)
            if baseline is None:
                raise not_found("VersionSnapshot", baseline_version_id)
            metrics = self._repo.list_metrics(workspace_id, target.dataset_id)
            units = {f"saved.{m.name}": m.unit for m in metrics if m.unit}
            directions = {f"saved.{m.name}": m.direction for m in metrics}
            comparison = compare_snapshots(
                baseline.snapshot,
                target.snapshot,
                baseline_dataset_id=baseline.dataset_id,
                current_dataset_id=target.dataset_id,
                metric_units=units,
                metric_directions=directions,
            )

        rid = report_id or new_id()
        report = build_report_model(
            report_id=rid,
            workspace_id=workspace_id,
            dataset_id=target.dataset_id,
            snapshot=target.snapshot,
            generated_at=self._clock.now(),
            issues=issues,
            remediations=remediations,
            comparison=comparison,
            audit_events=audit_events,
        )
        self._repo.save_report(report)
        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="report.generated",
            target_type="report",
            target_id=report.report_id,
            detail={
                "dataset_id": report.dataset_id,
                "version_id": version_id,
                "content_hash": report.content_hash,
            },
        )
        return report

    def get_report(self, principal: Principal, report_id: Id) -> ReportModel:
        """Retrieve a generated ReportModel (404 if in another workspace)."""
        self._auth.require(principal, Permission.REPORT_READ)
        workspace_id = _require_workspace(principal)
        report = self._repo.get_report(workspace_id, report_id)
        if report is None:
            raise not_found("Report", report_id)
        return report

    def export_report(
        self,
        principal: Principal,
        report_id: Id,
        fmt: ReportFormat,
    ) -> tuple[bytes, str]:
        """Render and export a report in HTML, PDF, or CSV format, recording an audit event.

        Row-level remediation CSV export requires ``Permission.REPORT_EXPORT_ROWS``.
        Returns ``(payload_bytes, media_type)``.
        """
        if fmt == ReportFormat.REMEDIATION_CSV:
            self._auth.require(principal, Permission.REPORT_EXPORT_ROWS)
        else:
            self._auth.require(principal, Permission.REPORT_READ)

        workspace_id = _require_workspace(principal)
        report = self._repo.get_report(workspace_id, report_id)
        if report is None:
            raise not_found("Report", report_id)

        if fmt == ReportFormat.HTML:
            payload = render_html(report).encode("utf-8")
            media_type = "text/html; charset=utf-8"
        elif fmt == ReportFormat.PDF:
            payload = render_pdf(report, pdf_backend=self._pdf_backend)
            media_type = "application/pdf"
        elif fmt == ReportFormat.ISSUES_CSV:
            payload = render_issues_csv(report).encode("utf-8")
            media_type = "text/csv; charset=utf-8"
        else:
            payload = render_remediation_log_csv(report).encode("utf-8")
            media_type = "text/csv; charset=utf-8"

        self._record_audit(
            principal=principal,
            workspace_id=workspace_id,
            action="report.exported",
            target_type="report",
            target_id=report_id,
            detail={"format": fmt.value, "content_hash": report.content_hash},
        )
        return payload, media_type

    def _record_audit(
        self,
        *,
        principal: Principal,
        workspace_id: Id,
        action: str,
        target_type: str,
        target_id: Id | None,
        detail: dict[str, Any],
    ) -> None:
        event = AuditEvent(
            event_id=new_id(),
            at=self._clock.now(),
            actor_id=principal.user_id,
            workspace_id=workspace_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            detail=detail,
        )
        self._audit.record(event)
