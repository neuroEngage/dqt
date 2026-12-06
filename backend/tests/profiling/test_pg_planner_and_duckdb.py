"""Tests for PostgresProfilePlanner, PgProfiler, and Polars vs DuckDB agreement (T3.5)."""

from __future__ import annotations

from typing import Any

import polars as pl
import pytest

from dq.contracts.enums import SourceKind
from dq.contracts.models import ColumnInfo, DatasetRef, SamplingPolicy
from dq.profiling.adapters.pg_profiler import PgProfiler
from dq.profiling.adapters.polars_profiler import PolarsProfiler
from dq.profiling.domain.pg_planner import (
    PostgresProfilePlanner,
    chunk_columns,
    should_sample,
)
from dq.profiling.domain.stats import ProfilingConfig
from dq.testing.fakes import (
    FakeClock,
    FakeDatasetReader,
    FakeProgressReporter,
    FakeSourceConnector,
)

pytestmark = pytest.mark.unit


def test_pg_planner_sql_generation() -> None:
    planner = PostgresProfilePlanner()
    meta_sql = planner.build_metadata_query("public", "orders")
    assert "pg_class" in meta_sql
    assert "reltuples" in meta_sql

    assert should_sample(-1, SamplingPolicy()) == (False, None)
    assert should_sample(100, SamplingPolicy(max_exact_rows=1000)) == (False, None)
    is_est, pct = should_sample(
        10_000_000, SamplingPolicy(max_exact_rows=5_000_000, target_sample_rows=1_000_000)
    )
    assert is_est is True
    assert pct == pytest.approx(10.0)

    cols = [ColumnInfo(name=f"c{i}", data_type="integer") for i in range(45)]
    chunks = chunk_columns(cols, 40)
    assert [len(c) for c in chunks] == [40, 5]

    agg_sql = planner.build_chunk_agg_query(
        "public",
        "orders",
        [
            ColumnInfo(name="amount", data_type="double precision"),
            ColumnInfo(name="email", data_type="text"),
            ColumnInfo(name="raw_json", data_type="jsonb"),
            ColumnInfo(name="geom", data_type="geometry"),
        ],
        sample_pct=10.0,
        seed=42,
    )
    assert "TABLESAMPLE SYSTEM (10.0) REPEATABLE (42)" in agg_sql
    assert "PERCENTILE_CONT" in agg_sql
    assert "raw_json" in agg_sql  # null count only

    hist_sql = planner.build_histogram_query(
        "public", "orders", "amount", min_val=0.0, max_val=100.0, bins=10
    )
    assert "width_bucket" in hist_sql.lower()


def test_polars_and_duckdb_sql_agree_on_golden_frame(
    golden_frame: pl.DataFrame, clock: FakeClock
) -> None:
    # Filter out NaN/Inf? No, golden_frame HAS NaN/Inf in score, disguised nulls in city, etc.!
    # Both PolarsProfiler and PgProfiler (via DuckDB) must agree on golden_frame!
    reader = FakeDatasetReader({"customers": golden_frame})
    polars_prof = PolarsProfiler(reader, clock=clock).profile(
        DatasetRef(
            dataset_id="customers",
            version_id="v1",
            source_id="s1",
            kind=SourceKind.FILE,
            relation="memory",
        ),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )

    connector = FakeSourceConnector({"public.customers": golden_frame})
    pg_prof = PgProfiler(connector, clock=clock, dialect="duckdb").profile(
        DatasetRef(
            dataset_id="customers",
            version_id="v1",
            source_id="s1",
            kind=SourceKind.POSTGRESQL,
            relation="public.customers",
        ),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )

    assert polars_prof.row_count == pg_prof.row_count
    p_cols = {c.name: c for c in polars_prof.columns}
    g_cols = {c.name: c for c in pg_prof.columns}
    assert set(p_cols) == set(g_cols)

    for name, pc in p_cols.items():
        gc = g_cols[name]
        assert pc.null_count == gc.null_count, name
        assert pc.blank_count == gc.blank_count, name
        assert pc.placeholder_count == gc.placeholder_count, name
        assert pc.distinct_count == gc.distinct_count, name
        if pc.mean is not None and gc.mean is not None:
            assert pc.mean == pytest.approx(gc.mean, rel=1e-6), name
        if pc.std is not None and gc.std is not None:
            assert pc.std == pytest.approx(gc.std, rel=1e-6), name
        if pc.median is not None and gc.median is not None:
            assert pc.median == pytest.approx(gc.median, rel=1e-6), name
        if pc.p25 is not None and gc.p25 is not None:
            assert pc.p25 == pytest.approx(gc.p25, rel=1e-6), name
        if pc.p75 is not None and gc.p75 is not None:
            assert pc.p75 == pytest.approx(gc.p75, rel=1e-6), name
        if pc.p95 is not None and gc.p95 is not None:
            assert pc.p95 == pytest.approx(gc.p95, rel=1e-6), name


def test_pg_profiler_chunk_timeout_yields_column_error(clock: FakeClock) -> None:
    df = pl.DataFrame({"ok_col": [1, 2, 3], "bad_col": [4, 5, 6]})

    class FailingChunkConnector(FakeSourceConnector):
        def run_readonly(
            self,
            sql: str,
            params: dict[str, Any] | None = None,
            *,
            limit: int,
            timeout_s: int,
            trusted: bool = False,
        ) -> pl.DataFrame:
            if "bad_col" in sql:
                raise TimeoutError("statement timeout")
            return super().run_readonly(
                sql, params, limit=limit, timeout_s=timeout_s, trusted=trusted
            )

    connector = FailingChunkConnector({"public.t": df})
    prof = PgProfiler(
        connector,
        config=ProfilingConfig(chunk_size=1),
        clock=clock,
        dialect="duckdb",
    ).profile(
        DatasetRef(
            dataset_id="t",
            version_id="v1",
            source_id="s1",
            kind=SourceKind.POSTGRESQL,
            relation="public.t",
        ),
        columns=None,
        sampling=SamplingPolicy(),
        progress=FakeProgressReporter(),
    )
    cols = {c.name: c for c in prof.columns}
    assert cols["ok_col"].error is None
    assert cols["ok_col"].mean == 2.0
    assert cols["bad_col"].error is not None
    assert "statement timeout" in cols["bad_col"].error
