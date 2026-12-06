"""Public API for the insights module."""

from dq.insights.adapters.renderers import (
    PdfBackend,
    render_html,
    render_issues_csv,
    render_pdf,
    render_remediation_log_csv,
    sanitize_csv_cell,
)
from dq.insights.adapters.repo import (
    InMemoryInsightsRepo,
    InsightsRepo,
    SqlAlchemyInsightsRepo,
    StoredSnapshot,
)
from dq.insights.api import create_insights_router
from dq.insights.domain.compare import compare_snapshots, round_metric
from dq.insights.domain.report_builder import PDF_ISSUE_LIMIT, build_report_model
from dq.insights.domain.sql_guard import prepare_saved_metric_sql, quote_relation
from dq.insights.domain.types import (
    ComparisonOutput,
    HistogramOverlay,
    HistogramOverlayBin,
    IssueRegisterEntry,
    MetricDirection,
    RemediationSummary,
    ReportAuditEntry,
    ReportDimensionSummary,
    ReportFormat,
    ReportModel,
    ReportSection,
    RowRemediationLogEntry,
    SavedMetricSpec,
)
from dq.insights.models import ReportRow, SavedMetricRow, VersionSnapshotRow
from dq.insights.service import InsightsService

__all__ = [
    "PDF_ISSUE_LIMIT",
    "ComparisonOutput",
    "HistogramOverlay",
    "HistogramOverlayBin",
    "InMemoryInsightsRepo",
    "InsightsRepo",
    "InsightsService",
    "IssueRegisterEntry",
    "MetricDirection",
    "PdfBackend",
    "RemediationSummary",
    "ReportAuditEntry",
    "ReportDimensionSummary",
    "ReportFormat",
    "ReportModel",
    "ReportRow",
    "ReportSection",
    "RowRemediationLogEntry",
    "SavedMetricRow",
    "SavedMetricSpec",
    "SqlAlchemyInsightsRepo",
    "StoredSnapshot",
    "VersionSnapshotRow",
    "build_report_model",
    "compare_snapshots",
    "create_insights_router",
    "prepare_saved_metric_sql",
    "quote_relation",
    "render_html",
    "render_issues_csv",
    "render_pdf",
    "render_remediation_log_csv",
    "round_metric",
    "sanitize_csv_cell",
]
