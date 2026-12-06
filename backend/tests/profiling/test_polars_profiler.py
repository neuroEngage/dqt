"""Unit tests for PolarsProfiler covering all T3 edge cases (T3.2)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import polars as pl
import pytest

from dq.contracts.enums import ErrorCode, SemanticType, SourceKind
from dq.contracts.models import DatasetRef, SamplingPolicy
from dq.platform.errors import AppError
from dq.profiling.adapters.polars_profiler import PolarsProfiler
from dq.profiling.domain.stats import ProfilingConfig
from dq.testing.fakes import FakeClock, FakeDatasetReader, FakeProgressReporter

pytestmark = pytest.mark.unit


def _ref(dataset_id: str = "ds1", version_id: str = "v1") -> DatasetRef:
    return DatasetRef(
        dataset_id=dataset_id,
        version_id=version_id,
        source_id="src1",
        kind=SourceKind.FILE,
        relation="memory",
    )


def test_empty_table_and_one_row_table(clock: FakeClock) -> None:
    reader = FakeDatasetReader()
    empty_df = pl.DataFrame(
        {"a": pl.Series([], dtype=pl.Int64), "b": pl.Series([], dtype=pl.String)}
    )
    reader.register("empty", empty_df)
    profiler = PolarsProfiler(reader, clock=clock)
    prof = profiler.profile(
        _ref("empty"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    assert prof.row_count == 0
    assert prof.columns[0].null_pct == 0.0

    one_df = pl.DataFrame({"a": [42], "b": ["hello"]})
    reader.register("one", one_df)
    prof_one = profiler.profile(
        _ref("one"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    assert prof_one.row_count == 1
    assert prof_one.columns[0].min == 42.0
    assert prof_one.columns[0].median == 42.0
    assert len(prof_one.columns[0].histogram) == 1


def test_all_null_constant_distinct_and_boolean(clock: FakeClock) -> None:
    df = pl.DataFrame(
        {
            "all_null": pl.Series([None, None, None], dtype=pl.Float64),
            "constant": [7, 7, 7],
            "all_distinct": [1, 2, 3],
            "flag": [True, False, True],
        }
    )
    reader = FakeDatasetReader({"ds": df})
    prof = PolarsProfiler(reader, clock=clock).profile(
        _ref("ds"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    cols = {c.name: c for c in prof.columns}
    assert cols["all_null"].null_count == 3
    assert cols["all_null"].mean is None
    assert cols["all_null"].histogram == []

    assert cols["constant"].distinct_count == 1
    assert len(cols["constant"].histogram) == 1
    assert cols["constant"].skewness is None

    assert cols["all_distinct"].distinct_count == 3
    assert cols["flag"].distinct_count == 2
    assert cols["flag"].mean is None


def test_nan_inf_negative_zero_and_big_ints(clock: FakeClock) -> None:
    big1 = 2**53 + 11
    big2 = 2**53 + 99
    df = pl.DataFrame(
        {
            "floats": [float("nan"), float("inf"), float("-inf"), -0.0, 10.0, 20.0],
            "big_ints": pl.Series([big1, big2, big1, big2, big1, big2], dtype=pl.Int64),
        }
    )
    reader = FakeDatasetReader({"ds": df})
    prof = PolarsProfiler(reader, clock=clock).profile(
        _ref("ds"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    cols = {c.name: c for c in prof.columns}
    fl = cols["floats"]
    assert fl.null_count == 0
    assert fl.min == 0.0
    assert fl.max == 20.0
    assert fl.mean == pytest.approx(10.0)
    assert fl.median == pytest.approx(10.0)
    assert sum(b.count for b in fl.histogram) == 3

    bi = cols["big_ints"]
    assert bi.min == str(big1)
    assert bi.max == str(big2)


def test_strings_unicode_long_whitespace_and_masking(clock: FakeClock) -> None:
    long_text = "Z" * 10_050
    emails = ["alice@domain.com"] * 6 + ["rare@domain.com"] * 2 + [f"u{i}@d.com" for i in range(20)]
    n = len(emails)
    texts = [long_text, "   ", "N/A", "👨‍👩‍👧‍👦", "שלום", "e\u0301"] + ["normal"] * (n - 6)
    df = pl.DataFrame({"email": emails, "txt": texts})
    reader = FakeDatasetReader({"ds": df})
    prof = PolarsProfiler(reader, clock=clock).profile(
        _ref("ds"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    cols = {c.name: c for c in prof.columns}
    assert cols["email"].semantic_type == SemanticType.EMAIL
    # k < 5 hidden and email masked
    assert all(vc.count >= 5 for vc in cols["email"].top_values)
    assert cols["email"].top_values[0].value == "a***@d***.com"

    assert cols["txt"].blank_count == 1
    assert cols["txt"].placeholder_count == 1
    assert cols["txt"].max_length == 10_050
    assert any(vc.value == "Z" * 100 for vc in cols["txt"].top_values)


def test_sentinel_dates_tz_and_complex_columns(clock: FakeClock) -> None:
    df = pl.DataFrame(
        {
            "d": [date(1, 1, 1), date(1970, 1, 1), date(9999, 12, 31)],
            "ts_naive": [
                datetime(2024, 1, 1, 12, 0),
                datetime(2024, 1, 2, 12, 0),
                datetime(2024, 1, 3, 12, 0),
            ],
            "ts_utc": pl.Series(
                [
                    datetime(2024, 1, 1, 12, 0, tzinfo=UTC),
                    datetime(2024, 1, 2, 12, 0, tzinfo=UTC),
                    datetime(2024, 1, 3, 12, 0, tzinfo=UTC),
                ]
            ),
            "arr": [[1, 2], None, [3]],
            "obj": [{"a": 1}, {"a": 2}, None],
        }
    )
    reader = FakeDatasetReader({"ds": df})
    prof = PolarsProfiler(reader, clock=clock).profile(
        _ref("ds"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    cols = {c.name: c for c in prof.columns}
    assert cols["d"].min == "0001-01-01"
    assert cols["d"].max == "9999-12-31"
    assert cols["ts_naive"].min is not None
    assert cols["ts_utc"].max is not None
    assert cols["arr"].null_count == 1
    assert cols["arr"].distinct_count is None
    assert cols["obj"].null_count == 1
    assert cols["obj"].distinct_count is None


def test_wide_1000_columns_sampling_and_cancellation(clock: FakeClock) -> None:
    wide = pl.DataFrame({f"c{i}": [i, i + 1] for i in range(1000)})
    reader = FakeDatasetReader({"wide": wide})
    progress = FakeProgressReporter()
    prof = PolarsProfiler(reader, config=ProfilingConfig(chunk_size=40), clock=clock).profile(
        _ref("wide"),
        columns=None,
        sampling=SamplingPolicy(),
        progress=progress,
    )
    assert len(prof.columns) == 1000
    assert progress.updates[-1][0] == 100.0
    assert "1000 of 1000 columns" in progress.updates[-1][1]

    # Sampled run reproducibility
    big_df = pl.DataFrame({"x": list(range(200))})
    reader.register("big", big_df)
    policy = SamplingPolicy(max_exact_rows=50, target_sample_rows=40, seed=99)
    p1 = PolarsProfiler(reader, clock=clock).profile(
        _ref("big"), columns=None, sampling=policy, progress=FakeProgressReporter()
    )
    p2 = PolarsProfiler(reader, clock=clock).profile(
        _ref("big"), columns=None, sampling=policy, progress=FakeProgressReporter()
    )
    assert p1.is_estimated is True
    assert p1.sample_pct == pytest.approx(20.0)
    assert p1.columns[0].mean == p2.columns[0].mean

    # Cancellation
    cancel_progress = FakeProgressReporter(cancel_after=2)
    with pytest.raises(AppError) as exc_info:
        PolarsProfiler(reader, config=ProfilingConfig(chunk_size=1), clock=clock).profile(
            _ref("wide"),
            columns=["c0", "c1", "c2", "c3"],
            sampling=SamplingPolicy(),
            progress=cancel_progress,
        )
    assert exc_info.value.code == ErrorCode.JOB_CANCELLED
