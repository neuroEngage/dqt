"""Unit tests for domain stats, deltas, and privacy masking (T3.1)."""

from __future__ import annotations

import math

import pytest

from dq.contracts.enums import SemanticType
from dq.contracts.models import ColumnProfile, TableProfile, ValueCount
from dq.profiling.domain.masking import (
    apply_privacy_to_top_values,
    mask_email,
    mask_id,
    mask_phone,
    mask_value,
)
from dq.profiling.domain.stats import (
    ProfilingConfig,
    compute_histogram,
    compute_percentiles,
    compute_profile_deltas,
    compute_skewness,
    compute_top_k,
    format_numeric_bound,
    normalize_negative_zero,
)

pytestmark = pytest.mark.unit


def test_percentiles_and_nan_inf_exclusion() -> None:
    vals = [10.0, 20.0, 30.0, 40.0, float("nan"), float("inf"), float("-inf")]
    res = compute_percentiles(vals, (0.25, 0.50, 0.75))
    assert res[0.25] == pytest.approx(17.5)
    assert res[0.50] == pytest.approx(25.0)
    assert res[0.75] == pytest.approx(32.5)

    empty_res = compute_percentiles([float("nan"), float("inf")])
    assert all(v is None for v in empty_res.values())
    assert compute_percentiles([7.0])[0.50] == 7.0


def test_skewness_edge_cases() -> None:
    assert compute_skewness([1.0, 2.0]) is None
    assert compute_skewness([5.0, 5.0, 5.0, 5.0]) is None
    right_skewed = [1.0, 1.0, 1.0, 2.0, 10.0, 50.0]
    skew = compute_skewness(right_skewed)
    assert skew is not None and skew > 1.0


def test_histogram_min_eq_max_and_skewed() -> None:
    assert compute_histogram([]) == []
    const_bins = compute_histogram([42.0, 42.0, 42.0, float("nan")], bins=10)
    assert len(const_bins) == 1
    assert const_bins[0].lower == 42.0
    assert const_bins[0].upper == 42.0
    assert const_bins[0].count == 3

    bins = compute_histogram([1.0, 2.0, 3.0, 100.0], bins=5)
    assert len(bins) == 5
    assert sum(b.count for b in bins) == 4


def test_top_k_truncates_long_strings() -> None:
    long_str = "A" * 10_005
    counts = [(long_str, 10), ("short", 5), (None, 2)]
    top = compute_top_k(counts, k=3)
    assert top[0].value == "A" * 100
    assert top[0].count == 10
    assert top[1] == ValueCount(value="short", count=5)


def test_negative_zero_and_large_int_precision() -> None:
    nz = normalize_negative_zero(-0.0)
    assert nz == 0.0 and not math.copysign(1.0, nz) < 0
    assert normalize_negative_zero(None) is None

    big = 2**53 + 99
    formatted = format_numeric_bound(big)
    assert formatted == str(big)
    assert format_numeric_bound(42) == 42.0


def test_masking_and_k_anonymity() -> None:
    assert mask_email("alice@domain.com") == "a***@d***.com"
    assert mask_email("invalid") == "***"
    assert mask_phone("+1-415-555-2671").endswith("71")
    assert "*" in mask_phone("+1-415-555-2671")
    assert mask_id("CUST-000001") == "C***1"

    assert mask_value("alice@domain.com", SemanticType.EMAIL) == "a***@d***.com"
    assert mask_value("Mumbai", SemanticType.TEXT) == "Mumbai"

    raw = [
        ValueCount(value="alice@domain.com", count=10),
        ValueCount(value="rare@domain.com", count=4),
        ValueCount(value="bob@domain.com", count=5),
    ]
    masked = apply_privacy_to_top_values(raw, SemanticType.EMAIL)
    assert len(masked) == 2
    assert all(vc.count >= 5 for vc in masked)
    assert {vc.value for vc in masked} == {"a***@d***.com", "b***@d***.com"}

    unmasked = apply_privacy_to_top_values(raw, SemanticType.EMAIL, allow_raw_pii=True)
    assert len(unmasked) == 3
    assert unmasked[1].value == "rare@domain.com"


def test_profile_deltas_and_stale_detection() -> None:
    prev = TableProfile(
        dataset_id="d1",
        version_id="v1",
        row_count=1000,
        columns=[
            ColumnProfile(name="a", data_type="Int64", row_count=1000, null_count=100, mean=10.0),
            ColumnProfile(name="old_col", data_type="String", row_count=1000),
        ],
    )
    curr = TableProfile(
        dataset_id="d1",
        version_id="v2",
        row_count=1200,
        columns=[
            ColumnProfile(name="a", data_type="Int64", row_count=1200, null_count=60, mean=12.0),
            ColumnProfile(name="new_col", data_type="String", row_count=1200),
        ],
    )
    delta = compute_profile_deltas(prev, curr, stale_drift_pct=10.0)
    assert delta.row_count_delta == 200
    assert delta.row_drift_pct == pytest.approx(20.0)
    assert delta.is_stale_source is True
    by_name = {c.name: c for c in delta.column_deltas}
    assert by_name["a"].null_pct_delta == pytest.approx(-5.0)
    assert by_name["a"].mean_delta == pytest.approx(2.0)
    assert by_name["new_col"].added is True
    assert by_name["old_col"].removed is True

    cfg1 = ProfilingConfig(top_k=10)
    cfg2 = ProfilingConfig(top_k=20)
    assert cfg1.config_hash() != cfg2.config_hash()
