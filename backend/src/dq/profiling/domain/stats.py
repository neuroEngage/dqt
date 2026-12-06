"""Pure statistical types and helpers for profiling."""

from __future__ import annotations

import math
from collections.abc import Sequence

from pydantic import Field

from dq.contracts.models import DTO, HistogramBin, TableProfile, ValueCount
from dq.platform.hashing import sha256_canonical

DEFAULT_PLACEHOLDERS: tuple[str, ...] = (
    "N/A",
    "NA",
    "n/a",
    "na",
    "None",
    "none",
    "NONE",
    "NULL",
    "null",
    "Unknown",
    "unknown",
    "-",
    "--",
    "?",
    "",
)

MAX_EXACT_INT_FLOAT = 2**53


class ProfilingConfig(DTO):
    """Configuration for a profiling run; hashed into the cache key."""

    top_k: int = 10
    histogram_bins: int = 20
    long_string_threshold: int = 10_000
    long_string_truncate: int = 100
    placeholders: tuple[str, ...] = DEFAULT_PLACEHOLDERS
    default_phone_region: str = "US"
    allow_raw_pii: bool = False
    k_anonymity_min: int = 5
    semantic_sample_rows: int = 10_000
    semantic_min_non_null: int = 20
    semantic_confidence_threshold: float = 0.95
    chunk_size: int = 40
    query_timeout_s: int = 30
    stale_row_drift_pct: float = 10.0

    def config_hash(self) -> str:
        """Return a deterministic SHA-256 hash of this configuration."""
        return sha256_canonical(self.model_dump(mode="json"))


class ColumnDelta(DTO):
    """Delta between two runs for a single column."""

    name: str
    null_pct_delta: float | None = None
    distinct_count_delta: int | None = None
    mean_delta: float | None = None
    added: bool = False
    removed: bool = False


class ProfileDelta(DTO):
    """Comparison between the previous and current profiling runs."""

    previous_row_count: int
    current_row_count: int
    row_count_delta: int
    row_drift_pct: float
    is_stale_source: bool
    column_deltas: list[ColumnDelta] = Field(default_factory=list)


def normalize_negative_zero(value: float | None) -> float | None:
    """Convert -0.0 to 0.0; pass through None and other floats."""
    if value is None:
        return None
    if value == 0.0:
        return 0.0
    return value


def filter_finite(values: Sequence[float | int]) -> list[float]:
    """Return finite float values, excluding NaN and +/-Inf, normalizing -0.0."""
    out: list[float] = []
    for v in values:
        fv = float(v)
        if math.isfinite(fv):
            out.append(0.0 if fv == 0.0 else fv)
    return out


_MIN_SKEW_SAMPLES = 3


def format_numeric_bound(value: int | float | str | None) -> float | str | None:
    """Format min/max bound, preserving integers beyond 2^53 as strings."""
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value) if abs(value) > MAX_EXACT_INT_FLOAT else float(value)
    if not math.isfinite(value):
        return None
    return 0.0 if value == 0.0 else value


def compute_percentiles(
    values: Sequence[float | int],
    percentiles: Sequence[float] = (0.25, 0.50, 0.75, 0.95),
) -> dict[float, float | None]:
    """Compute linear-interpolated percentiles over finite values.

    Excludes NaN and +/-Inf. Returns None for all percentiles if no finite values exist.
    """
    finite = sorted(filter_finite(values))
    if not finite:
        return dict.fromkeys(percentiles)

    n = len(finite)
    result: dict[float, float | None] = {}
    for p in percentiles:
        if n == 1:
            result[p] = finite[0]
            continue
        idx = p * (n - 1)
        lo = math.floor(idx)
        hi = math.ceil(idx)
        if lo == hi:
            result[p] = finite[lo]
        else:
            frac = idx - lo
            val = finite[lo] + frac * (finite[hi] - finite[lo])
            result[p] = 0.0 if val == 0.0 else val
    return result


def compute_skewness(values: Sequence[float | int]) -> float | None:
    """Compute sample Fisher-Pearson skewness over finite values.

    Returns None when fewer than 3 finite values exist or standard deviation is zero.
    """
    finite = filter_finite(values)
    n = len(finite)
    if n < _MIN_SKEW_SAMPLES:
        return None
    mean = sum(finite) / n
    m2 = sum((x - mean) ** 2 for x in finite) / n
    if m2 == 0.0:
        return None
    std_pop = math.sqrt(m2)
    m3 = sum((x - mean) ** 3 for x in finite) / n
    # Adjusted Fisher-Pearson standardized moment coefficient
    g1 = m3 / (std_pop**3)
    adj = math.sqrt(n * (n - 1)) / (n - 2)
    res = adj * g1
    return 0.0 if res == 0.0 else res


def compute_histogram(
    values: Sequence[float | int],
    *,
    bins: int = 20,
) -> list[HistogramBin]:
    """Build equal-width histogram bins over finite values.

    When min == max, returns a single bin containing all finite values.
    Excludes NaN and +/-Inf.
    """
    if bins < 1:
        raise ValueError("bins must be >= 1")
    finite = filter_finite(values)
    if not finite:
        return []
    lo = min(finite)
    hi = max(finite)
    if lo == hi:
        return [HistogramBin(lower=lo, upper=hi, count=len(finite))]

    width = (hi - lo) / bins
    counts = [0] * bins
    for v in finite:
        idx = int((v - lo) / width)
        if idx >= bins:
            idx = bins - 1
        elif idx < 0:
            idx = 0
        counts[idx] += 1

    result: list[HistogramBin] = []
    for i in range(bins):
        b_lo = lo + i * width
        b_hi = hi if i == bins - 1 else lo + (i + 1) * width
        result.append(HistogramBin(lower=b_lo, upper=b_hi, count=counts[i]))
    return result


def truncate_long_value(
    value: str | None,
    *,
    threshold: int = 10_000,
    truncate_to: int = 100,
) -> str | None:
    """Truncate strings longer than threshold to truncate_to characters."""
    if value is None:
        return None
    if len(value) > threshold:
        return value[:truncate_to]
    return value


def compute_top_k(
    counts: Sequence[tuple[str | None, int]],
    *,
    k: int = 10,
    long_threshold: int = 10_000,
    truncate_to: int = 100,
) -> list[ValueCount]:
    """Sort and truncate top-k value counts deterministically."""
    if k <= 0:
        return []
    merged: dict[str | None, int] = {}
    for raw_val, cnt in counts:
        val = truncate_long_value(raw_val, threshold=long_threshold, truncate_to=truncate_to)
        merged[val] = merged.get(val, 0) + cnt
    ordered = sorted(
        merged.items(),
        key=lambda item: (-item[1], "" if item[0] is None else item[0]),
    )
    return [ValueCount(value=v, count=c) for v, c in ordered[:k]]


def compute_profile_deltas(
    previous: TableProfile,
    current: TableProfile,
    *,
    stale_drift_pct: float = 10.0,
) -> ProfileDelta:
    """Compute 'vs last run' deltas and detect stale sources (> 10% row drift)."""
    prev_rows = previous.row_count
    curr_rows = current.row_count
    row_delta = curr_rows - prev_rows
    if prev_rows == 0:
        drift_pct = 0.0 if curr_rows == 0 else 100.0
    else:
        drift_pct = abs(row_delta) * 100.0 / prev_rows

    prev_cols = {c.name: c for c in previous.columns}
    curr_cols = {c.name: c for c in current.columns}

    col_deltas: list[ColumnDelta] = []
    for name in sorted(set(prev_cols) | set(curr_cols)):
        p_col = prev_cols.get(name)
        c_col = curr_cols.get(name)
        if p_col is None and c_col is not None:
            col_deltas.append(ColumnDelta(name=name, added=True))
        elif p_col is not None and c_col is None:
            col_deltas.append(ColumnDelta(name=name, removed=True))
        elif p_col is not None and c_col is not None:
            distinct_delta = (
                c_col.distinct_count - p_col.distinct_count
                if c_col.distinct_count is not None and p_col.distinct_count is not None
                else None
            )
            mean_delta = (
                c_col.mean - p_col.mean
                if c_col.mean is not None and p_col.mean is not None
                else None
            )
            col_deltas.append(
                ColumnDelta(
                    name=name,
                    null_pct_delta=c_col.null_pct - p_col.null_pct,
                    distinct_count_delta=distinct_delta,
                    mean_delta=mean_delta,
                )
            )

    return ProfileDelta(
        previous_row_count=prev_rows,
        current_row_count=curr_rows,
        row_count_delta=row_delta,
        row_drift_pct=drift_pct,
        is_stale_source=drift_pct > stale_drift_pct,
        column_deltas=col_deltas,
    )


__all__ = [
    "DEFAULT_PLACEHOLDERS",
    "MAX_EXACT_INT_FLOAT",
    "ColumnDelta",
    "ProfileDelta",
    "ProfilingConfig",
    "compute_histogram",
    "compute_percentiles",
    "compute_profile_deltas",
    "compute_skewness",
    "compute_top_k",
    "filter_finite",
    "format_numeric_bound",
    "normalize_negative_zero",
    "truncate_long_value",
]
