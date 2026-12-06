"""Pure comparison engine for VersionSnapshots (T6.3)."""

from __future__ import annotations

from dq.contracts.enums import ErrorCode
from dq.contracts.models import (
    ComparisonResult,
    HistogramBin,
    Id,
    MetricDelta,
    VersionSnapshot,
)
from dq.insights.domain.types import (
    ComparisonOutput,
    HistogramOverlay,
    HistogramOverlayBin,
    MetricDirection,
)
from dq.platform.errors import AppError

METRIC_ROUND_DECIMALS = 2

_LOWER_IS_BETTER_TOKENS = (
    "null_count",
    "null_pct",
    "total_nulls",
    "blank_count",
    "total_blanks",
    "placeholder_count",
    "total_placeholders",
    "violations",
    "total_violations",
    "invalid_pct",
    "rules.failed",
    "rules.warning",
)

_HIGHER_IS_BETTER_TOKENS = (
    "quality.overall",
    "quality.dimension.",
    "completeness",
    "validity",
    "uniqueness",
    "consistency",
    "accuracy",
    "timeliness",
    "rules.passed",
)

_PP_SUFFIXES = ("_pct", ".null_pct", ".invalid_pct", "_score")
_ROWS_SUFFIXES = (
    "_count",
    "_rows",
    ".total_nulls",
    ".total_blanks",
    ".total_placeholders",
    ".total_violations",
    ".distinct_count",
)


def round_metric(value: float, decimals: int = METRIC_ROUND_DECIMALS) -> float:
    """Round a metric value consistently across comparison UI and reports."""
    rounded = round(value, decimals)
    return 0.0 if rounded == 0.0 else rounded


def infer_metric_unit(metric: str) -> str:
    """Infer display unit ('pp', 'rows', or '') from a stable metric key."""
    if metric in {"table.column_count", "rules.total"}:
        return ""
    if (
        metric == "quality.overall"
        or metric.startswith("quality.dimension.")
        or metric.endswith(_PP_SUFFIXES)
    ):
        return "pp"
    if metric.endswith(_ROWS_SUFFIXES):
        return "rows"
    return ""


def infer_metric_direction(metric: str) -> MetricDirection:
    """Infer whether higher or lower values represent improvement."""
    if any(tok in metric for tok in _LOWER_IS_BETTER_TOKENS):
        return MetricDirection.LOWER_IS_BETTER
    if any(tok in metric for tok in _HIGHER_IS_BETTER_TOKENS):
        return MetricDirection.HIGHER_IS_BETTER
    return MetricDirection.NEUTRAL


def compute_improved(delta: float, direction: MetricDirection) -> bool | None:
    """Return True if improved, False if regressed, None if no change or neutral."""
    if delta == 0.0 or direction == MetricDirection.NEUTRAL:
        return None
    if direction == MetricDirection.HIGHER_IS_BETTER:
        return delta > 0.0
    return delta < 0.0


def compute_percent_change(baseline: float, current: float) -> float | None:
    """Compute percentage change relative to baseline; returns None when baseline is 0."""
    if baseline == 0.0:
        return None
    return round_metric(((current - baseline) / abs(baseline)) * 100.0)


def align_histograms(
    baseline_histograms: dict[str, list[HistogramBin]],
    current_histograms: dict[str, list[HistogramBin]],
) -> dict[str, HistogramOverlay]:
    """Align histogram bins across baseline and current snapshots by (lower, upper, label)."""
    overlays: dict[str, HistogramOverlay] = {}
    all_columns = sorted(set(baseline_histograms.keys()) | set(current_histograms.keys()))

    for col in all_columns:
        base_map: dict[tuple[float | None, float | None, str | None], int] = {}
        curr_map: dict[tuple[float | None, float | None, str | None], int] = {}

        for b in baseline_histograms.get(col, []):
            key = (b.lower, b.upper, b.label)
            base_map[key] = base_map.get(key, 0) + b.count
        for b in current_histograms.get(col, []):
            key = (b.lower, b.upper, b.label)
            curr_map[key] = curr_map.get(key, 0) + b.count

        all_keys = sorted(
            set(base_map.keys()) | set(curr_map.keys()),
            key=lambda k: (
                k[0] is None,
                k[0] if k[0] is not None else 0.0,
                k[1] is None,
                k[1] if k[1] is not None else 0.0,
                k[2] or "",
            ),
        )
        bins = [
            HistogramOverlayBin(
                lower=k[0],
                upper=k[1],
                label=k[2],
                baseline_count=base_map.get(k, 0),
                current_count=curr_map.get(k, 0),
                delta=curr_map.get(k, 0) - base_map.get(k, 0),
            )
            for k in all_keys
        ]
        overlays[col] = HistogramOverlay(column=col, bins=bins)

    return overlays


def compare_snapshots(
    baseline: VersionSnapshot,
    current: VersionSnapshot,
    *,
    baseline_dataset_id: Id | None = None,
    current_dataset_id: Id | None = None,
    metric_units: dict[str, str] | None = None,
    metric_directions: dict[str, MetricDirection] | None = None,
) -> ComparisonOutput:
    """Compare two VersionSnapshots and return deltas, percent changes, and histogram overlays.

    Edge cases:
    - Different datasets -> raises AppError(VALIDATION_ERROR).
    - baseline == current (or all deltas zero) -> zero deltas and 'no change' summary.
    - Metric present in only one snapshot -> missing side is None (not 0), delta is None.
    - Zero baseline -> percent_change is None.
    """
    if (
        baseline_dataset_id is not None
        and current_dataset_id is not None
        and baseline_dataset_id != current_dataset_id
    ):
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Cannot compare versions from different datasets",
            {
                "baseline_dataset_id": baseline_dataset_id,
                "current_dataset_id": current_dataset_id,
            },
        )

    units = metric_units or {}
    directions = metric_directions or {}

    all_metrics = sorted(set(baseline.metrics.keys()) | set(current.metrics.keys()))
    deltas: list[MetricDelta] = []
    percent_changes: dict[str, float | None] = {}

    for metric in all_metrics:
        in_base = metric in baseline.metrics
        in_curr = metric in current.metrics
        base_val = round_metric(baseline.metrics[metric]) if in_base else None
        curr_val = round_metric(current.metrics[metric]) if in_curr else None
        unit = units.get(metric, infer_metric_unit(metric))
        direction = directions.get(metric, infer_metric_direction(metric))

        if base_val is None or curr_val is None:
            deltas.append(
                MetricDelta(
                    metric=metric,
                    baseline=base_val,
                    current=curr_val,
                    delta=None,
                    unit=unit,
                    improved=None,
                )
            )
            percent_changes[metric] = None
            continue

        raw_delta = current.metrics[metric] - baseline.metrics[metric]
        delta = round_metric(raw_delta)
        improved = compute_improved(delta, direction)
        pct_change = compute_percent_change(baseline.metrics[metric], current.metrics[metric])

        deltas.append(
            MetricDelta(
                metric=metric,
                baseline=base_val,
                current=curr_val,
                delta=delta,
                unit=unit,
                improved=improved,
            )
        )
        percent_changes[metric] = pct_change

    overlays = align_histograms(baseline.histograms, current.histograms)
    result = ComparisonResult(
        baseline_version_id=baseline.version_id,
        current_version_id=current.version_id,
        deltas=deltas,
    )

    if baseline.version_id == current.version_id or all(
        d.delta == 0.0 for d in deltas if d.delta is not None
    ):
        summary_text = (
            f"Comparison of {baseline.label} to {current.label}: no change across all metrics."
        )
    else:
        improved_count = sum(1 for d in deltas if d.improved is True)
        regressed_count = sum(1 for d in deltas if d.improved is False)
        summary_text = (
            f"Comparison of {baseline.label} to {current.label}: "
            f"{improved_count} metrics improved, {regressed_count} regressed."
        )

    return ComparisonOutput(
        result=result,
        percent_changes=percent_changes,
        histograms=overlays,
        summary_text=summary_text,
    )
