"""Tests for PolarsEngine, PostgresEngine, NULL contract, and Polars-vs-DuckDB equivalence."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlglot import exp

from dq.contracts.enums import CheckStatus, Dimension, PredicateOp, Severity, SourceKind
from dq.contracts.models import DatasetRef, Predicate, Recipe, RecipeStep, RuleSpec
from dq.quality.adapters.polars_engine import PolarsEngine
from dq.quality.adapters.postgres_engine import PostgresEngine
from dq.quality.domain.catalogue import EMAIL_REGEX, PHONE_E164_PRAGMATIC_REGEX
from dq.testing.fakes import FakeClock, FakeDatasetReader, FakeSourceConnector


def _make_ref(
    dataset_id: str = "d1",
    relation: str = "public.items",
    row_key: list[str] | None = None,
    source_id: str = "s1",
    recipe: Recipe | None = None,
) -> DatasetRef:
    return DatasetRef(
        dataset_id=dataset_id,
        version_id="v1",
        source_id=source_id,
        kind=SourceKind.FILE,
        relation=relation,
        row_key=row_key if row_key is not None else ["id"],
        recipe=recipe,
    )


def _rule(
    op: PredicateOp,
    column: str | None = "val",
    args: dict | None = None,
    *,
    children: list[Predicate] | None = None,
    columns: list[str] | None = None,
    warn_pct: float = 0.1,
    fail_pct: float = 1.0,
) -> RuleSpec:
    cols = columns if columns is not None else ([column] if column else [])
    return RuleSpec(
        rule_id=f"r_{op.value}",
        rule_code=op.value.upper(),
        name=op.value,
        dimension=Dimension.VALIDITY,
        columns=cols,
        predicate=Predicate(
            op=op,
            column=column,
            args=args or {},
            children=children or [],
        ),
        severity=Severity.MEDIUM,
        warn_pct=warn_pct,
        fail_pct=fail_pct,
    )


def _eval_both(
    df: pl.DataFrame,
    rule: RuleSpec,
    *,
    ref_tables: dict[str, pl.DataFrame] | None = None,
    row_key: list[str] | None = None,
    now: datetime | None = None,
    accepted_values: set[str] | None = None,
) -> tuple[int, int, int, int]:
    """Evaluate with both PolarsEngine and PostgresEngine (DuckDB) and return counts."""
    clk = FakeClock(now or datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC))
    reader = FakeDatasetReader({"d1": df})
    tables = {"public.items": df}
    if ref_tables:
        tables.update(ref_tables)
    conn = FakeSourceConnector(tables)

    pl_engine = PolarsEngine(reader, clock=clk, reference_frames=ref_tables)
    pg_engine = PostgresEngine(conn, clock=clk)

    ref_file = _make_ref(row_key=row_key)
    res_pl = pl_engine.evaluate(ref_file, rule, key_sample=20, accepted_values=accepted_values)
    res_pg = pg_engine.evaluate(ref_file, rule, key_sample=20, accepted_values=accepted_values)
    assert res_pl.error is None, res_pl.error
    assert res_pg.error is None, res_pg.error
    return res_pl.checked_rows, res_pl.violations, res_pg.checked_rows, res_pg.violations


@pytest.mark.unit
def test_null_contract_all_ops_polars_and_sql_agree() -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)
    df = pl.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "txt": [None, "   ", "N/A", "ok"],
            "num": [None, 5.0, 15.0, 25.0],
            "other": [None, 10.0, 10.0, 30.0],
            "dt": [
                None,
                datetime(2026, 5, 25, 0, 0),
                datetime(2020, 1, 1, 0, 0),
                datetime(2027, 1, 1, 0, 0),
            ],
            "fk": [None, 100, 999, 100],
        }
    )
    ref_df = pl.DataFrame({"id": [100, 200]})

    cases = [
        (_rule(PredicateOp.NOT_NULL, "txt"), 1),
        (_rule(PredicateOp.NOT_BLANK, "txt"), 2),
        (_rule(PredicateOp.NOT_PLACEHOLDER, "txt"), 2),  # None and N/A
        (
            _rule(PredicateOp.MATCHES_REGEX, "txt", {"pattern": "^[a-z]+$"}),
            2,
        ),  # "   " and "N/A"; None passes
        (
            _rule(PredicateOp.IN_SET, "txt", {"values": ["ok", "N/A"]}),
            1,
        ),  # "   " fails; None passes
        (_rule(PredicateOp.BETWEEN, "num", {"min": 10, "max": 30}), 1),  # 5.0 fails; None passes
        (
            _rule(PredicateOp.LENGTH_BETWEEN, "txt", {"min": 2, "max": 2}),
            2,
        ),  # "   " (len 3) and "N/A" (len 3) fail; None passes
        (_rule(PredicateOp.UNIQUE, "fk"), 2),  # 100 appears twice; None never collides
        (
            _rule(
                PredicateOp.FK_EXISTS, "fk", {"ref_table": "public.parents", "ref_columns": ["id"]}
            ),
            1,
        ),  # 999; None skipped
        (_rule(PredicateOp.COLUMN_ORDER, "num", {"other": "other"}), 1),  # 15 > 10; None passes
        (_rule(PredicateOp.NOT_FUTURE, "dt"), 1),  # 2027-01-01; None passes
        (_rule(PredicateOp.WITHIN_AGE, "dt", {"max_days": 30}), 1),  # 2020-01-01; None passes
    ]
    for rule, expected_violations in cases:
        c_pl, v_pl, c_pg, v_pg = _eval_both(
            df, rule, ref_tables={"public.parents": ref_df}, now=now
        )
        assert c_pl == c_pg == 4
        assert v_pl == expected_violations, (
            f"Polars mismatch for {rule.predicate.op}: {v_pl} != {expected_violations}"
        )
        assert v_pg == expected_violations, (
            f"Postgres/DuckDB mismatch for {rule.predicate.op}: {v_pg} != {expected_violations}"
        )


@pytest.mark.unit
def test_no_duplicate_rows_nulls_compare_equal() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "a": [None, None, "x"], "b": [10, 10, 20]})
    rule = _rule(
        PredicateOp.NO_DUPLICATE_ROWS, column=None, args={"columns": ["a", "b"]}, columns=["a", "b"]
    )
    _, v_pl, _, v_pg = _eval_both(df, rule)
    assert v_pl == 2
    assert v_pg == 2


@pytest.mark.unit
def test_case_insensitive_unique_and_case_consistent() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "code": ["abc", "ABC", "xyz"]})
    uniq_ci = _rule(PredicateOp.UNIQUE, "code", {"case_insensitive": True})
    _, v_pl, _, v_pg = _eval_both(df, uniq_ci)
    assert v_pl == v_pg == 2

    cc = _rule(PredicateOp.CASE_CONSISTENT, "code", {"mode": "dominant"})
    _, v_pl2, _, v_pg2 = _eval_both(df, cc)
    assert v_pl2 == v_pg2 == 1


@pytest.mark.unit
def test_composite_fk_and_cross_source_fk_skipped() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "k1": [1, None, 9], "k2": ["a", "b", "z"]})
    ref_df = pl.DataFrame({"p1": [1], "p2": ["a"]})
    rule = _rule(
        PredicateOp.FK_EXISTS,
        column=None,
        columns=["k1", "k2"],
        args={"columns": ["k1", "k2"], "ref_table": "public.parents", "ref_columns": ["p1", "p2"]},
    )
    _, v_pl, _, v_pg = _eval_both(df, rule, ref_tables={"public.parents": ref_df})
    assert v_pl == v_pg == 1  # (None, "b") skipped, (9, "z") fails

    cross_rule = _rule(
        PredicateOp.FK_EXISTS,
        column="k1",
        args={
            "ref_table": "other.parents",
            "ref_columns": ["p1"],
            "ref_source_id": "s2",
        },
    )
    pl_engine = PolarsEngine(FakeDatasetReader({"d1": df}))
    res = pl_engine.evaluate(_make_ref(source_id="s1"), cross_rule, key_sample=10)
    assert res.status == CheckStatus.PASSED
    assert res.error is not None and "Cross-source" in res.error


@pytest.mark.unit
def test_outliers_iqr_zscore_edge_cases() -> None:
    # n < 20 -> skipped (0 violations)
    small_df = pl.DataFrame({"id": list(range(10)), "val": [1.0] * 9 + [1000.0]})
    for op in (PredicateOp.NOT_OUTLIER_IQR, PredicateOp.NOT_OUTLIER_ZSCORE):
        _, v_pl, _, v_pg = _eval_both(small_df, _rule(op, "val"))
        assert v_pl == v_pg == 0

    # IQR == 0 or std == 0 -> skipped (0 violations)
    const_df = pl.DataFrame({"id": list(range(25)), "val": [5.0] * 25})
    for op in (PredicateOp.NOT_OUTLIER_IQR, PredicateOp.NOT_OUTLIER_ZSCORE):
        _, v_pl, _, v_pg = _eval_both(const_df, _rule(op, "val"))
        assert v_pl == v_pg == 0

    # Real outlier with n >= 20 and non-zero IQR
    outlier_df = pl.DataFrame(
        {"id": list(range(25)), "val": [float(i) for i in range(1, 25)] + [1000.0]}
    )
    for op in (PredicateOp.NOT_OUTLIER_IQR, PredicateOp.NOT_OUTLIER_ZSCORE):
        _, v_pl, _, v_pg = _eval_both(outlier_df, _rule(op, "val"))
        assert v_pl == v_pg == 1


@pytest.mark.unit
def test_email_phone_regex_and_reason_expr() -> None:
    emails = [
        "user+tag@example.com",
        '"quoted.local"@example.com',
        "münchen@bücher.example",
        f"{'a' * 80}@example.com",
        "no-at.example.com",
        "two@@example.com",
        "bad space@example.com",
        "user@incomplete",
    ]
    df = pl.DataFrame({"id": list(range(1, len(emails) + 1)), "email": emails})
    email_rule = _rule(PredicateOp.MATCHES_REGEX, "email", {"pattern": EMAIL_REGEX})
    engine = PolarsEngine(FakeDatasetReader({"d1": df}))
    res = engine.evaluate(_make_ref(), email_rule, key_sample=10)
    assert res.violations == 4

    page = engine.affected_rows(_make_ref(), email_rule, offset=0, limit=10)
    reasons = {r.values["email"]: r.flag_reason for r in page.items}
    assert reasons["no-at.example.com"] == "Missing @"
    assert reasons["two@@example.com"] == "Multiple @"
    assert reasons["bad space@example.com"] == "Spaces in email"
    assert reasons["user@incomplete"] == "Incomplete domain"

    phones = ["+14155552671", "415-555-2671", "123", "555-CALL-NOW"]
    df_p = pl.DataFrame({"id": [1, 2, 3, 4], "phone": phones})
    phone_rule = _rule(PredicateOp.MATCHES_REGEX, "phone", {"pattern": PHONE_E164_PRAGMATIC_REGEX})
    res_p = PolarsEngine(FakeDatasetReader({"d1": df_p})).evaluate(
        _make_ref(), phone_rule, key_sample=10
    )
    assert res_p.violations == 2


@pytest.mark.unit
def test_empty_table_missing_col_numeric_regex_zero_width_and_no_row_key() -> None:
    # Empty table
    empty_df = pl.DataFrame(
        {"id": pl.Series([], dtype=pl.Int64), "val": pl.Series([], dtype=pl.String)}
    )
    r = _rule(PredicateOp.NOT_NULL, "val")
    c_pl, v_pl, c_pg, v_pg = _eval_both(empty_df, r)
    assert c_pl == c_pg == 0 and v_pl == v_pg == 0

    # Missing column -> RuleResult.error, no crash
    df = pl.DataFrame({"id": [1, 2], "val": ["123", "abc"]})
    missing_rule = _rule(PredicateOp.NOT_NULL, "dropped_col")
    res_err = PolarsEngine(FakeDatasetReader({"d1": df})).evaluate(
        _make_ref(), missing_rule, key_sample=5
    )
    assert res_err.error is not None and "dropped_col" in res_err.error

    # Regex on numeric column (cast to text)
    num_df = pl.DataFrame({"id": [1, 2], "code": [101, 9999]})
    num_regex = _rule(PredicateOp.MATCHES_REGEX, "code", {"pattern": r"^1\d{2}$"})
    _, v_pl, _, v_pg = _eval_both(num_df, num_regex)
    assert v_pl == v_pg == 1

    # Zero-width characters treated as blank
    zw_df = pl.DataFrame({"id": [1, 2], "txt": ["\u200b\u200c ", "ok"]})
    zw_rule = _rule(PredicateOp.NOT_BLANK, "txt")
    _, v_pl_zw, _, v_pg_zw = _eval_both(zw_df, zw_rule)
    assert v_pl_zw == v_pg_zw == 1

    # No row key -> row numbers + unstable keys warning
    eng = PolarsEngine(FakeDatasetReader({"d1": df}))
    res_nokey = eng.evaluate(
        _make_ref(row_key=[]),
        _rule(PredicateOp.MATCHES_REGEX, "val", {"pattern": r"^\d+$"}),
        key_sample=5,
    )
    assert res_nokey.failing_keys_sample == [{"__row_number": 2}]
    assert any("unstable keys" in w for w in eng.last_warnings)


@pytest.mark.unit
def test_remediation_label_and_accepted_values_and_thresholds() -> None:
    df = pl.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "status": ["Not available", "N/A", "custom_ok", "bad"],
        }
    )
    # "Not available" excluded from NOT_PLACEHOLDER and IN_SET
    ph_rule = _rule(PredicateOp.NOT_PLACEHOLDER, "status")
    _, v_pl, _, v_pg = _eval_both(df, ph_rule)
    assert v_pl == v_pg == 1  # only "N/A" fails

    in_rule = _rule(
        PredicateOp.IN_SET,
        "status",
        {"values": ["good"]},
        warn_pct=25.0,
        fail_pct=50.0,
    )
    # Without accepted_values: N/A, custom_ok, bad fail -> 3/4 = 75% >= 50% -> FAILED
    eng = PolarsEngine(FakeDatasetReader({"d1": df}))
    res1 = eng.evaluate(_make_ref(), in_rule, key_sample=10)
    assert res1.violations == 3
    assert res1.status == CheckStatus.FAILED

    # With accepted_values={"N/A", "custom_ok"}: only "bad" fails -> 1/4 = 25% == warn_pct
    res2 = eng.evaluate(_make_ref(), in_rule, key_sample=10, accepted_values={"N/A", "custom_ok"})
    assert res2.violations == 1
    assert res2.status == CheckStatus.WARNING


@pytest.mark.unit
def test_postgres_engine_keyset_paging_and_virtual_version() -> None:
    df = pl.DataFrame({"id": [1, 2, 3, 4, 5], "val": [None, None, "ok", None, None]})
    conn = FakeSourceConnector({"public.items": df})
    pg = PostgresEngine(
        conn,
        recipe_sql_builder=lambda ref: exp.select("id", "val").from_(
            exp.table_("items", db="public")
        ),
    )
    ref = _make_ref(recipe=Recipe(steps=[RecipeStep(step_id="s1", fix_type="trim", column="val")]))
    rule = _rule(PredicateOp.NOT_NULL, "val")
    page1 = pg.affected_rows(ref, rule, offset=0, limit=2)
    assert page1.total == 4
    assert [r.key["id"] for r in page1.items] == [1, 2]

    page2 = pg.affected_rows(ref, rule, offset=0, limit=2, keyset_after={"id": 2})
    assert [r.key["id"] for r in page2.items] == [4, 5]


@pytest.mark.unit
@settings(max_examples=20, deadline=None)
@given(
    vals=st.lists(
        st.one_of(st.none(), st.integers(min_value=-50, max_value=150)),
        min_size=1,
        max_size=25,
    )
)
def test_property_polars_vs_duckdb_equivalence(vals: list[int | None]) -> None:
    df = pl.DataFrame(
        {
            "id": list(range(1, len(vals) + 1)),
            "x": pl.Series(vals, dtype=pl.Int64),
        }
    )
    pred = Predicate(
        op=PredicateOp.AND,
        children=[
            Predicate(op=PredicateOp.NOT_NULL, column="x"),
            Predicate(op=PredicateOp.BETWEEN, column="x", args={"min": 0, "max": 100}),
        ],
    )
    rule = RuleSpec(
        rule_id="prop_1",
        rule_code="PROP_01",
        name="prop",
        dimension=Dimension.ACCURACY,
        columns=["x"],
        predicate=pred,
    )
    c_pl, v_pl, c_pg, v_pg = _eval_both(df, rule)
    assert c_pl == c_pg == len(vals)
    assert v_pl == v_pg


@pytest.mark.unit
def test_sql_compiler_composites_case_modes_and_reasons() -> None:
    df = pl.DataFrame(
        {
            "id": [1, 2, 3],
            "txt": ["abc", "ABC", "Abc"],
            "dt": ["2026-01-01", "2026-06-15", "2026-12-31"],
        }
    )
    # OR and NOT composites
    or_rule = _rule(
        PredicateOp.OR,
        column=None,
        columns=["txt"],
        children=[
            Predicate(op=PredicateOp.CASE_CONSISTENT, column="txt", args={"mode": "lower"}),
            Predicate(op=PredicateOp.CASE_CONSISTENT, column="txt", args={"mode": "upper"}),
        ],
    )
    _, v_pl, _, v_pg = _eval_both(df, or_rule)
    assert v_pl == v_pg == 1

    not_rule = _rule(
        PredicateOp.NOT,
        column=None,
        columns=["txt"],
        children=[Predicate(op=PredicateOp.CASE_CONSISTENT, column="txt", args={"mode": "title"})],
    )
    _, v_pl_n, _, v_pg_n = _eval_both(df, not_rule)
    assert v_pl_n == v_pg_n == 1

    # Date BETWEEN
    dt_rule = _rule(
        PredicateOp.BETWEEN,
        "dt",
        {"min": "2026-02-01", "max": "2026-11-30"},
    )
    _, v_pl_d, _, v_pg_d = _eval_both(df, dt_rule)
    assert v_pl_d == v_pg_d == 2

    # PostgresEngine affected_rows with search and flag_reason
    conn = FakeSourceConnector({"public.items": df})
    pg = PostgresEngine(conn)
    ref = _make_ref()
    page = pg.affected_rows(ref, dt_rule, offset=0, limit=10, search="2026-01")
    assert page.total == 1
    assert page.items[0].flag_reason == "Value out of allowed range"
