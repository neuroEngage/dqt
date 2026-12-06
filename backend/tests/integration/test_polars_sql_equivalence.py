"""Property-based integration tests verifying Polars vs SQL (DuckDB) equivalence (T10.4).

Covers:
1. Every ``PredicateOp`` in ``dq.contracts.enums.PredicateOp`` using ``PolarsEngine``
   and ``PostgresEngine`` (via DuckDB).
2. Every ``FixHandler`` in ``dq.remediation`` using ``apply_polars_step`` and
   ``step_to_select`` (via DuckDB).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import duckdb
import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlglot import exp

from dq.contracts.enums import Dimension, PredicateOp, Severity, SourceKind
from dq.contracts.models import DatasetRef, Predicate, RecipeStep, RuleSpec
from dq.quality.adapters.polars_engine import PolarsEngine
from dq.quality.adapters.postgres_engine import PostgresEngine
from dq.remediation.domain.polars_ops import apply_polars_step
from dq.remediation.domain.sql_handlers import step_to_select
from dq.testing.fakes import FakeClock, FakeDatasetReader, FakeSourceConnector

NOW = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)


def _make_ref(row_key: list[str] | None = None) -> DatasetRef:
    return DatasetRef(
        dataset_id="d_equiv",
        version_id="v1",
        source_id="s1",
        kind=SourceKind.FILE,
        relation="public.items",
        row_key=row_key if row_key is not None else ["id"],
    )


def _make_rule(
    op: PredicateOp,
    column: str | None,
    args: dict[str, Any] | None = None,
    *,
    children: list[Predicate] | None = None,
    columns: list[str] | None = None,
) -> RuleSpec:
    cols = columns if columns is not None else ([column] if column else [])
    return RuleSpec(
        rule_id=f"r_{op.value}",
        rule_code=op.value.upper(),
        name=op.value,
        dimension=Dimension.VALIDITY,
        columns=cols,
        predicate=Predicate(op=op, column=column, args=args or {}, children=children or []),
        severity=Severity.MEDIUM,
        warn_pct=0.1,
        fail_pct=1.0,
    )


def _eval_predicate_both(
    df: pl.DataFrame,
    rule: RuleSpec,
    *,
    ref_tables: dict[str, pl.DataFrame] | None = None,
) -> tuple[int, int, int, int]:
    clk = FakeClock(NOW)
    reader = FakeDatasetReader({"d_equiv": df})
    tables = {"public.items": df}
    if ref_tables:
        tables.update(ref_tables)
    conn = FakeSourceConnector(tables)

    pl_engine = PolarsEngine(reader, clock=clk, reference_frames=ref_tables)
    pg_engine = PostgresEngine(conn, clock=clk)
    ref = _make_ref()

    res_pl = pl_engine.evaluate(ref, rule, key_sample=20)
    res_pg = pg_engine.evaluate(ref, rule, key_sample=20)
    assert res_pl.error is None, f"Polars error: {res_pl.error}"
    assert res_pg.error is None, f"SQL error: {res_pg.error}"
    return res_pl.checked_rows, res_pl.violations, res_pg.checked_rows, res_pg.violations


def _run_fix_both(
    df: pl.DataFrame,
    step: RecipeStep,
    *,
    sort_by: list[str] | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    polars_out = apply_polars_step(df.lazy(), step).collect()

    con = duckdb.connect()
    try:
        con.register("t", df.to_arrow())
        sel = step_to_select(step, exp.table_("t"), list(df.columns))
        sql = sel.sql("duckdb")
        sql_out = pl.from_arrow(con.sql(sql).to_arrow_table())
        assert isinstance(sql_out, pl.DataFrame)
    finally:
        con.close()

    if sort_by:
        polars_out = polars_out.sort(sort_by, nulls_last=True)
        sql_out = sql_out.sort(sort_by, nulls_last=True)
    return polars_out, sql_out


# ---------------------------------------------------------------------------
# T10.4 Part 1: PredicateOp equivalence (all 19 ops)
# ---------------------------------------------------------------------------

_text_st = st.one_of(
    st.none(),
    st.sampled_from(["", "   ", "N/A", "na", "None", "-", "?", "ok", "OK", "Abc", "abc123", "a_b"]),
)
_num_st = st.one_of(st.none(), st.integers(min_value=-50, max_value=150))
_float_st = st.one_of(
    st.none(),
    st.floats(min_value=-100.0, max_value=100.0, allow_nan=False, allow_infinity=False),
)


@pytest.mark.unit
@settings(max_examples=10, deadline=None)
@given(vals=st.lists(_text_st, min_size=1, max_size=20))
def test_predicate_text_ops_equivalence(vals: list[str | None]) -> None:
    df = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "txt": pl.Series(vals, dtype=pl.String)}
    )
    ops = [
        _make_rule(PredicateOp.NOT_NULL, "txt"),
        _make_rule(PredicateOp.NOT_BLANK, "txt"),
        _make_rule(PredicateOp.NOT_PLACEHOLDER, "txt"),
        _make_rule(PredicateOp.MATCHES_REGEX, "txt", {"pattern": r"^[a-z]+$"}),
        _make_rule(PredicateOp.IN_SET, "txt", {"values": ["ok", "Abc"]}),
        _make_rule(PredicateOp.LENGTH_BETWEEN, "txt", {"min": 2, "max": 4}),
        _make_rule(PredicateOp.CASE_CONSISTENT, "txt", {"mode": "lower"}),
        _make_rule(PredicateOp.CASE_CONSISTENT, "txt", {"mode": "dominant"}),
        _make_rule(PredicateOp.UNIQUE, "txt"),
    ]
    for rule in ops:
        c_pl, v_pl, c_pg, v_pg = _eval_predicate_both(df, rule)
        assert c_pl == c_pg == len(vals), f"checked_rows mismatch for {rule.predicate.op}"
        assert v_pl == v_pg, f"violations mismatch for {rule.predicate.op}: pl={v_pl}, pg={v_pg}"


@pytest.mark.unit
@settings(max_examples=10, deadline=None)
@given(
    a=st.lists(_num_st, min_size=1, max_size=20),
    b=st.lists(_num_st, min_size=1, max_size=20),
)
def test_predicate_numeric_and_composite_ops_equivalence(
    a: list[int | None],
    b: list[int | None],
) -> None:
    n = min(len(a), len(b))
    a, b = a[:n], b[:n]
    df = pl.DataFrame(
        {
            "id": list(range(1, n + 1)),
            "a": pl.Series(a, dtype=pl.Int64),
            "b": pl.Series(b, dtype=pl.Int64),
        }
    )
    ref_df = pl.DataFrame({"id": [0, 10, 20, 30, 40, 50]})

    rules = [
        _make_rule(PredicateOp.BETWEEN, "a", {"min": 0, "max": 100}),
        _make_rule(PredicateOp.COLUMN_ORDER, "a", {"other": "b"}, columns=["a", "b"]),
        _make_rule(
            PredicateOp.FK_EXISTS,
            "a",
            {"ref_table": "public.refs", "ref_columns": ["id"], "columns": ["a"]},
        ),
        _make_rule(
            PredicateOp.NO_DUPLICATE_ROWS, None, {"columns": ["a", "b"]}, columns=["a", "b"]
        ),
        _make_rule(
            PredicateOp.AND,
            None,
            children=[
                Predicate(op=PredicateOp.NOT_NULL, column="a"),
                Predicate(op=PredicateOp.BETWEEN, column="a", args={"min": 0, "max": 100}),
            ],
            columns=["a"],
        ),
        _make_rule(
            PredicateOp.OR,
            None,
            children=[
                Predicate(op=PredicateOp.BETWEEN, column="a", args={"min": 0, "max": 50}),
                Predicate(op=PredicateOp.BETWEEN, column="b", args={"min": 0, "max": 50}),
            ],
            columns=["a", "b"],
        ),
        _make_rule(
            PredicateOp.NOT,
            None,
            children=[Predicate(op=PredicateOp.BETWEEN, column="a", args={"min": 0, "max": 50})],
            columns=["a"],
        ),
    ]
    for rule in rules:
        c_pl, v_pl, c_pg, v_pg = _eval_predicate_both(df, rule, ref_tables={"public.refs": ref_df})
        assert c_pl == c_pg == n
        assert v_pl == v_pg, f"violations mismatch for {rule.predicate.op}: pl={v_pl}, pg={v_pg}"


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    offsets=st.lists(
        st.one_of(st.none(), st.integers(min_value=-400, max_value=400)),
        min_size=1,
        max_size=20,
    )
)
def test_predicate_temporal_ops_equivalence(offsets: list[int | None]) -> None:
    dts = [None if d is None else NOW.replace(tzinfo=None) + timedelta(days=d) for d in offsets]
    df = pl.DataFrame(
        {"id": list(range(1, len(dts) + 1)), "dt": pl.Series(dts, dtype=pl.Datetime("us"))}
    )
    for rule in [
        _make_rule(PredicateOp.NOT_FUTURE, "dt"),
        _make_rule(PredicateOp.WITHIN_AGE, "dt", {"max_days": 180}),
    ]:
        c_pl, v_pl, c_pg, v_pg = _eval_predicate_both(df, rule)
        assert c_pl == c_pg == len(dts)
        assert v_pl == v_pg, f"violations mismatch for {rule.predicate.op}: pl={v_pl}, pg={v_pg}"


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(vals=st.lists(_float_st, min_size=22, max_size=35))
def test_predicate_outlier_ops_equivalence(vals: list[float | None]) -> None:
    # Ensure at least 20 non-null values so outlier rules evaluate (not skipped)
    non_null = [v for v in vals if v is not None]
    if len(non_null) < 20:
        vals = [float(i) for i in range(20)] + vals
    df = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "val": pl.Series(vals, dtype=pl.Float64)}
    )
    for op, args in [
        (PredicateOp.NOT_OUTLIER_IQR, {"k": 1.5}),
        (PredicateOp.NOT_OUTLIER_ZSCORE, {"threshold": 2.5}),
    ]:
        rule = _make_rule(op, "val", args)
        c_pl, v_pl, c_pg, v_pg = _eval_predicate_both(df, rule)
        assert c_pl == c_pg == len(vals)
        assert v_pl == v_pg, f"violations mismatch for {op}: pl={v_pl}, pg={v_pg}"


# ---------------------------------------------------------------------------
# T10.4 Part 2: FixHandler equivalence (all 14 handlers)
# ---------------------------------------------------------------------------


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    vals=st.lists(
        st.one_of(st.none(), st.floats(-50.0, 50.0, allow_nan=False, allow_infinity=False)),
        min_size=1,
        max_size=20,
    )
)
def test_fix_numeric_handlers_equivalence(vals: list[float | None]) -> None:
    df = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "num": pl.Series(vals, dtype=pl.Float64)}
    )

    for step in [
        RecipeStep(
            step_id="1", fix_type="impute_numeric", column="num", params={"resolved_value": 0.0}
        ),
        RecipeStep(
            step_id="2",
            fix_type="clip_outliers",
            column="num",
            params={"lower": -10.0, "upper": 10.0},
        ),
        RecipeStep(
            step_id="3", fix_type="drop_null_rows", column="num", params={"confirm_drop": True}
        ),
    ]:
        p_out, s_out = _run_fix_both(df, step, sort_by=["id"])
        assert p_out["id"].to_list() == s_out["id"].to_list()
        for pv, sv in zip(p_out["num"].to_list(), s_out["num"].to_list(), strict=True):
            if pv is None or sv is None:
                assert pv is None and sv is None
            else:
                assert abs(pv - sv) < 1e-9


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    vals=st.lists(
        st.one_of(
            st.none(),
            st.sampled_from(["  hello   world ", "FOO", "bar", "N/A", "Mumbai", "mumbai"]),
        ),
        min_size=1,
        max_size=20,
    )
)
def test_fix_text_handlers_equivalence(vals: list[str | None]) -> None:
    df = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "txt": pl.Series(vals, dtype=pl.String)}
    )

    for step in [
        RecipeStep(
            step_id="1",
            fix_type="impute_text",
            column="txt",
            params={"resolved_value": "Not available"},
        ),
        RecipeStep(
            step_id="2",
            fix_type="replace_invalid",
            column="txt",
            params={"invalid_values": ["N/A"], "replacement": None},
        ),
        RecipeStep(step_id="3", fix_type="trim", column="txt", params={}),
        RecipeStep(step_id="4", fix_type="collapse_spaces", column="txt", params={}),
        RecipeStep(step_id="5", fix_type="change_case", column="txt", params={"case": "lower"}),
        RecipeStep(
            step_id="6",
            fix_type="standardize_categories",
            column="txt",
            params={"mapping": {"mumbai": "Mumbai"}},
        ),
    ]:
        p_out, s_out = _run_fix_both(df, step, sort_by=["id"])
        assert p_out.to_dicts() == s_out.to_dicts(), f"Mismatch for {step.fix_type}"


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    vals=st.lists(
        st.one_of(st.none(), st.sampled_from(["a", "A", "b", "c"])),
        min_size=1,
        max_size=20,
    )
)
def test_fix_dedupe_equivalence(vals: list[str | None]) -> None:
    df = pl.DataFrame({"id": list(range(1, len(vals) + 1)), "k": pl.Series(vals, dtype=pl.String)})
    step = RecipeStep(
        step_id="1",
        fix_type="dedupe",
        params={"subset": ["k"], "keep": "first", "order_by": ["id"], "case_insensitive": True},
    )
    p_out, s_out = _run_fix_both(df, step, sort_by=["id"])
    assert p_out.to_dicts() == s_out.to_dicts()


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    vals=st.lists(
        st.one_of(st.none(), st.sampled_from(["$1,234.50", "(42)", "15%", "bad", "100"])),
        min_size=1,
        max_size=20,
    )
)
def test_fix_strip_symbols_and_cast_type_equivalence(vals: list[str | None]) -> None:
    df = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "raw": pl.Series(vals, dtype=pl.String)}
    )

    strip_step = RecipeStep(
        step_id="1",
        fix_type="strip_symbols",
        column="raw",
        params={"symbols": ["$", ","], "strip_currency": True, "strip_thousands": True},
    )
    p1, s1 = _run_fix_both(df, strip_step, sort_by=["id"])
    assert p1.to_dicts() == s1.to_dicts()

    cast_step = RecipeStep(
        step_id="2",
        fix_type="cast_type",
        column="raw",
        params={"target_type": "float", "on_error": "null"},
    )
    p2, s2 = _run_fix_both(df, cast_step, sort_by=["id"])
    assert p2["id"].to_list() == s2["id"].to_list()
    for pv, sv in zip(p2["raw"].to_list(), s2["raw"].to_list(), strict=True):
        if pv is None or sv is None:
            assert pv is None and sv is None
        else:
            assert abs(pv - sv) < 1e-9


@pytest.mark.unit
@settings(max_examples=15, deadline=None)
@given(
    vals=st.lists(
        st.one_of(st.none(), st.sampled_from(["2026-01-15", "01/20/2026", "2026/03/05"])),
        min_size=1,
        max_size=15,
    )
)
def test_fix_normalize_dates_and_fill_dates_equivalence(vals: list[str | None]) -> None:
    df = pl.DataFrame({"id": list(range(1, len(vals) + 1)), "dt": pl.Series(vals, dtype=pl.String)})
    norm_step = RecipeStep(
        step_id="1",
        fix_type="normalize_dates",
        column="dt",
        params={"date_order": "mdy"},
    )
    p1, s1 = _run_fix_both(df, norm_step, sort_by=["id"])
    assert p1.to_dicts() == s1.to_dicts()

    # fill_dates on Date column with default strategy
    date_vals = [
        None if v is None else date(2026, 1, 1) + timedelta(days=i) for i, v in enumerate(vals)
    ]
    df_dates = pl.DataFrame(
        {"id": list(range(1, len(vals) + 1)), "dt": pl.Series(date_vals, dtype=pl.Date)}
    )
    fill_step = RecipeStep(
        step_id="2",
        fix_type="fill_dates",
        column="dt",
        params={"strategy": "default", "resolved_value": date(2026, 1, 1)},
    )
    p2, s2 = _run_fix_both(df_dates, fill_step, sort_by=["id"])
    assert p2["id"].to_list() == s2["id"].to_list()
    assert [str(x) for x in p2["dt"].to_list()] == [str(x) for x in s2["dt"].to_list()]
