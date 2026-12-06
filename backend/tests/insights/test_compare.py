"""Unit tests for the pure comparison engine (T6.3)."""

from __future__ import annotations

import pytest

from dq.contracts.enums import Dimension, ErrorCode
from dq.contracts.models import (
    DimensionScore,
    HistogramBin,
    QualityScore,
    VersionSnapshot,
)
from dq.insights.domain.compare import compare_snapshots, round_metric
from dq.insights.domain.types import MetricDirection
from dq.platform.errors import AppError

pytestmark = pytest.mark.unit


def _snap(
    version_id: str,
    label: str,
    metrics: dict[str, float],
    histograms: dict[str, list[HistogramBin]] | None = None,
    overall: float = 80.0,
) -> VersionSnapshot:
    return VersionSnapshot(
        version_id=version_id,
        label=label,
        metrics=metrics,
        histograms=histograms or {},
        quality=QualityScore(
            overall=overall,
            label="Healthy",
            dimensions=[
                DimensionScore(dimension=Dimension.COMPLETENESS, score=overall, rules_evaluated=2)
            ],
        ),
    )


def test_baseline_equals_current_zero_deltas_and_no_change() -> None:
    snap = _snap(
        "v1",
        "v1",
        {"quality.overall": 92.5, "table.total_nulls": 10.0, "table.row_count": 100.0},
    )
    out = compare_snapshots(snap, snap, baseline_dataset_id="ds1", current_dataset_id="ds1")
    assert "no change" in out.summary_text.lower()
    for d in out.result.deltas:
        assert d.delta == 0.0
        assert d.improved is None
        assert out.percent_changes[d.metric] == 0.0


def test_different_datasets_rejected() -> None:
    s1 = _snap("v1", "v1", {"quality.overall": 80.0})
    s2 = _snap("v2", "v2", {"quality.overall": 90.0})
    with pytest.raises(AppError) as exc_info:
        compare_snapshots(s1, s2, baseline_dataset_id="ds1", current_dataset_id="ds2")
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


def test_metric_present_in_only_one_snapshot_is_none_not_zero() -> None:
    s1 = _snap("v1", "v1", {"quality.overall": 80.0, "col.a.null_count": 5.0})
    s2 = _snap("v2", "v2", {"quality.overall": 85.0, "col.b.null_count": 2.0})
    out = compare_snapshots(s1, s2)
    by_name = {d.metric: d for d in out.result.deltas}

    assert by_name["col.a.null_count"].baseline == 5.0
    assert by_name["col.a.null_count"].current is None
    assert by_name["col.a.null_count"].delta is None
    assert by_name["col.a.null_count"].improved is None
    assert out.percent_changes["col.a.null_count"] is None

    assert by_name["col.b.null_count"].baseline is None
    assert by_name["col.b.null_count"].current == 2.0
    assert by_name["col.b.null_count"].delta is None


def test_percent_change_with_zero_baseline() -> None:
    s1 = _snap("v1", "v1", {"table.total_nulls": 0.0})
    s2 = _snap("v2", "v2", {"table.total_nulls": 5.0})
    out = compare_snapshots(s1, s2)
    assert out.percent_changes["table.total_nulls"] is None
    delta = out.result.deltas[0]
    assert delta.delta == 5.0
    assert delta.improved is False  # more nulls is worse


def test_units_and_direction_semantics() -> None:
    s1 = _snap(
        "v1",
        "v1",
        {
            "quality.overall": 70.0,
            "quality.dimension.completeness": 65.0,
            "table.total_nulls": 50.0,
            "table.null_pct": 10.0,
            "rules.total_violations": 20.0,
            "rules.passed": 3.0,
            "table.row_count": 500.0,
        },
    )
    s2 = _snap(
        "v2",
        "v2",
        {
            "quality.overall": 85.0,
            "quality.dimension.completeness": 80.0,
            "table.total_nulls": 10.0,
            "table.null_pct": 2.0,
            "rules.total_violations": 5.0,
            "rules.passed": 5.0,
            "table.row_count": 480.0,
        },
    )
    out = compare_snapshots(
        s1,
        s2,
        metric_directions={"custom.metric": MetricDirection.HIGHER_IS_BETTER},
    )
    by_name = {d.metric: d for d in out.result.deltas}

    assert by_name["quality.overall"].unit == "pp"
    assert by_name["quality.overall"].improved is True

    assert by_name["quality.dimension.completeness"].unit == "pp"
    assert by_name["quality.dimension.completeness"].improved is True

    assert by_name["table.total_nulls"].unit == "rows"
    assert by_name["table.total_nulls"].improved is True

    assert by_name["table.null_pct"].unit == "pp"
    assert by_name["table.null_pct"].improved is True

    assert by_name["rules.total_violations"].unit == "rows"
    assert by_name["rules.total_violations"].improved is True

    assert by_name["rules.passed"].improved is True
    assert by_name["table.row_count"].unit == "rows"
    assert by_name["table.row_count"].improved is None


def test_aligned_histogram_overlays() -> None:
    s1 = _snap(
        "v1",
        "v1",
        {"quality.overall": 80.0},
        histograms={
            "age": [
                HistogramBin(lower=0.0, upper=10.0, count=5),
                HistogramBin(lower=10.0, upper=20.0, count=12),
            ],
            "country": [HistogramBin(label="US", count=10)],
        },
    )
    s2 = _snap(
        "v2",
        "v2",
        {"quality.overall": 90.0},
        histograms={
            "age": [
                HistogramBin(lower=10.0, upper=20.0, count=15),
                HistogramBin(lower=20.0, upper=30.0, count=3),
            ],
            "country": [
                HistogramBin(label="US", count=8),
                HistogramBin(label="CA", count=4),
            ],
        },
    )
    out = compare_snapshots(s1, s2)
    age_bins = out.histograms["age"].bins
    assert len(age_bins) == 3
    assert (age_bins[0].baseline_count, age_bins[0].current_count, age_bins[0].delta) == (5, 0, -5)
    assert (age_bins[1].baseline_count, age_bins[1].current_count, age_bins[1].delta) == (12, 15, 3)
    assert (age_bins[2].baseline_count, age_bins[2].current_count, age_bins[2].delta) == (0, 3, 3)

    country_bins = {b.label: b for b in out.histograms["country"].bins}
    assert country_bins["CA"].baseline_count == 0
    assert country_bins["CA"].current_count == 4
    assert country_bins["US"].delta == -2


def test_rounding_consistency() -> None:
    s1 = _snap("v1", "v1", {"quality.overall": 81.126})
    s2 = _snap("v2", "v2", {"quality.overall": 85.454})
    out = compare_snapshots(s1, s2)
    delta = out.result.deltas[0]
    assert delta.baseline == round_metric(81.126)
    assert delta.current == round_metric(85.454)
    assert delta.delta == round_metric(85.454 - 81.126)
