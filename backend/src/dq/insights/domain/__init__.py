"""Pure domain logic for the insights module."""

from dq.insights.domain.compare import (
    METRIC_ROUND_DECIMALS,
    align_histograms,
    compare_snapshots,
    compute_improved,
    compute_percent_change,
    infer_metric_direction,
    infer_metric_unit,
    round_metric,
)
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

__all__ = [
    "METRIC_ROUND_DECIMALS",
    "PDF_ISSUE_LIMIT",
    "ComparisonOutput",
    "HistogramOverlay",
    "HistogramOverlayBin",
    "IssueRegisterEntry",
    "MetricDirection",
    "RemediationSummary",
    "ReportAuditEntry",
    "ReportDimensionSummary",
    "ReportFormat",
    "ReportModel",
    "ReportSection",
    "RowRemediationLogEntry",
    "SavedMetricSpec",
    "align_histograms",
    "build_report_model",
    "compare_snapshots",
    "compute_improved",
    "compute_percent_change",
    "infer_metric_direction",
    "infer_metric_unit",
    "prepare_saved_metric_sql",
    "quote_relation",
    "round_metric",
]
