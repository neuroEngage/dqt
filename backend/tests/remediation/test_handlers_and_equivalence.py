"""Unit tests for all 14 FixHandlers, T5 edge cases, and Polars vs DuckDB SQL equivalence."""

from __future__ import annotations

import duckdb
import polars as pl
import pytest
from sqlglot import exp

from dq.contracts.enums import ErrorCode
from dq.contracts.models import ColumnProfile, RecipeStep, TableProfile, ValueCount
from dq.platform.errors import AppError
from dq.remediation.domain.handlers import default_registry
from dq.remediation.domain.polars_ops import apply_polars_step
from dq.remediation.domain.sql_handlers import step_to_select


def _run_both(
    df: pl.DataFrame,
    step: RecipeStep,
    *,
    sort_by: list[str] | None = None,
) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Execute ``step`` via Polars AND via sqlglot->DuckDB and return both DataFrames."""
    polars_out = apply_polars_step(df.lazy(), step).collect()

    con = duckdb.connect()
    con.register("t", df.to_arrow())
    sel = step_to_select(step, exp.table_("t"), list(df.columns))
    sql = sel.sql("duckdb")
    sql_out = pl.from_arrow(con.sql(sql).to_arrow_table())
    assert isinstance(sql_out, pl.DataFrame)

    if sort_by:
        polars_out = polars_out.sort(sort_by)
        sql_out = sql_out.sort(sort_by)
    return polars_out, sql_out


def _make_profile(columns: list[ColumnProfile], row_count: int = 10) -> TableProfile:
    return TableProfile(dataset_id="ds1", version_id="v1", row_count=row_count, columns=columns)


@pytest.mark.unit
def test_registry_has_all_14_handlers() -> None:
    reg = default_registry()
    expected = {
        "impute_numeric",
        "impute_text",
        "replace_invalid",
        "drop_null_rows",
        "dedupe",
        "trim",
        "collapse_spaces",
        "change_case",
        "standardize_categories",
        "cast_type",
        "strip_symbols",
        "clip_outliers",
        "normalize_dates",
        "fill_dates",
    }
    assert reg.list_types() == expected
    assert len(reg.list_metadata()) == 14


@pytest.mark.unit
def test_impute_numeric_edge_cases_and_equivalence() -> None:
    reg = default_registry()
    handler = reg.get("impute_numeric")

    # Recommend median when |skew| > 1, else mean
    skewed = ColumnProfile(
        name="amt",
        data_type="Int64",
        row_count=10,
        null_count=2,
        mean=50.0,
        median=10.0,
        skewness=2.5,
    )
    sym = ColumnProfile(
        name="amt",
        data_type="Int64",
        row_count=10,
        null_count=2,
        mean=10.0,
        median=10.0,
        skewness=0.2,
    )
    assert handler.recommend(skewed)["params"]["strategy"] == "median"
    assert handler.recommend(sym)["params"]["strategy"] == "mean"

    # All-NULL refused
    all_null = ColumnProfile(name="amt", data_type="Float64", row_count=10, null_count=10)
    assert not handler.applicable(all_null)
    with pytest.raises(AppError) as e1:
        handler.resolve(
            RecipeStep(
                step_id="1", fix_type="impute_numeric", column="amt", params={"strategy": "mean"}
            ),
            _make_profile([all_null]),
        )
    assert e1.value.code == ErrorCode.VALIDATION_ERROR

    # Key column forbidden
    with pytest.raises(AppError) as e2:
        handler.resolve(
            RecipeStep(
                step_id="1",
                fix_type="impute_numeric",
                column="amt",
                params={"strategy": "mean", "is_key": True},
            ),
            _make_profile([sym]),
        )
    assert e2.value.code == ErrorCode.VALIDATION_ERROR

    # Text column refused (numeric-as-text must be cast first)
    text_col = ColumnProfile(name="amt", data_type="Utf8", row_count=10, null_count=1, mean=5.0)
    assert not handler.applicable(text_col)
    with pytest.raises(AppError) as e3:
        handler.resolve(
            RecipeStep(
                step_id="1", fix_type="impute_numeric", column="amt", params={"strategy": "mean"}
            ),
            _make_profile([text_col]),
        )
    assert e3.value.code == ErrorCode.VALIDATION_ERROR

    # Mode tie-breaking: deterministic smallest value
    tied_col = ColumnProfile(
        name="amt",
        data_type="Int64",
        row_count=10,
        null_count=2,
        top_values=[ValueCount(value="20", count=3), ValueCount(value="10", count=3)],
    )
    resolved_mode = handler.resolve(
        RecipeStep(
            step_id="1", fix_type="impute_numeric", column="amt", params={"strategy": "mode"}
        ),
        _make_profile([tied_col]),
    )
    assert resolved_mode.params["resolved_value"] == 10

    # Median of integers (fractional -> float cast policy) & frozen constant
    int_col = ColumnProfile(name="amt", data_type="Int64", row_count=4, null_count=1, median=2.5)
    resolved_med = handler.resolve(
        RecipeStep(
            step_id="1", fix_type="impute_numeric", column="amt", params={"strategy": "median"}
        ),
        _make_profile([int_col]),
    )
    assert resolved_med.params["resolved_value"] == 2.5

    df = pl.DataFrame({"id": [1, 2, 3], "amt": [1, None, 4]})
    p_out, s_out = _run_both(df, resolved_med, sort_by=["id"])
    assert p_out["amt"].to_list() == [1.0, 2.5, 4.0]
    assert s_out["amt"].to_list() == [1.0, 2.5, 4.0]


@pytest.mark.unit
def test_impute_text_and_replace_invalid_equivalence() -> None:
    reg = default_registry()
    text_col = ColumnProfile(
        name="city",
        data_type="Utf8",
        row_count=5,
        null_count=1,
        top_values=[ValueCount(value="Boston", count=2), ValueCount(value="Austin", count=2)],
    )
    step_mode = reg.get("impute_text").resolve(
        RecipeStep(step_id="1", fix_type="impute_text", column="city", params={"strategy": "mode"}),
        _make_profile([text_col]),
    )
    assert step_mode.params["resolved_value"] == "Austin"

    df = pl.DataFrame({"id": [1, 2, 3], "city": ["NYC", None, "N/A"]})
    step_na = RecipeStep(
        step_id="1",
        fix_type="impute_text",
        column="city",
        params={"resolved_value": "Not available"},
    )
    p1, s1 = _run_both(df, step_na, sort_by=["id"])
    assert p1["city"].to_list() == ["NYC", "Not available", "N/A"]
    assert s1["city"].to_list() == ["NYC", "Not available", "N/A"]

    step_rep = RecipeStep(
        step_id="2",
        fix_type="replace_invalid",
        column="city",
        params={"invalid_values": ["N/A"], "replacement": None},
    )
    p2, s2 = _run_both(df, step_rep, sort_by=["id"])
    assert p2["city"].to_list() == ["NYC", None, None]
    assert s2["city"].to_list() == ["NYC", None, None]


@pytest.mark.unit
def test_drop_null_rows_threshold_and_fk_warning() -> None:
    reg = default_registry()
    handler = reg.get("drop_null_rows")
    col = ColumnProfile(name="email", data_type="Utf8", row_count=100, null_count=10)  # 10% > 5%

    with pytest.raises(AppError) as exc_info:
        handler.resolve(
            RecipeStep(step_id="1", fix_type="drop_null_rows", column="email"),
            _make_profile([col], row_count=100),
        )
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR
    assert exc_info.value.details["requires_confirmation"] is True

    resolved = handler.resolve(
        RecipeStep(
            step_id="1",
            fix_type="drop_null_rows",
            column="email",
            params={"confirm_drop": True, "fk_referenced": True},
        ),
        _make_profile([col], row_count=100),
    )
    assert resolved.params["warnings"]

    df = pl.DataFrame({"id": [1, 2, 3], "email": ["a@b.com", None, "c@d.com"]})
    p_out, s_out = _run_both(df, resolved, sort_by=["id"])
    assert p_out.to_dicts() == s_out.to_dicts()
    assert p_out.height == 2


@pytest.mark.unit
def test_dedupe_edge_cases_and_equivalence() -> None:
    reg = default_registry()
    handler = reg.get("dedupe")
    col = ColumnProfile(name="email", data_type="Utf8", row_count=4)

    # Refuse keep first/last on PG with no row key
    with pytest.raises(AppError) as exc_info:
        handler.resolve(
            RecipeStep(
                step_id="1",
                fix_type="dedupe",
                params={"subset": ["email"], "keep": "first", "source_kind": "postgresql"},
            ),
            _make_profile([col], row_count=4),
        )
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    # File order allowed; NULLs in subset compare equal; case-insensitive dedupe
    df = pl.DataFrame(
        {
            "id": [1, 2, 3, 4],
            "email": ["Alice@x.com", "alice@x.com", None, None],
        }
    )
    step = RecipeStep(
        step_id="1",
        fix_type="dedupe",
        params={
            "subset": ["email"],
            "keep": "first",
            "case_insensitive": True,
            "order_by": ["id"],
        },
    )
    p_out, s_out = _run_both(df, step, sort_by=["id"])
    assert p_out["id"].to_list() == [1, 3]
    assert s_out["id"].to_list() == [1, 3]


@pytest.mark.unit
def test_text_normalization_handlers_and_equivalence() -> None:
    df = pl.DataFrame(
        {
            "id": [1, 2, 3],
            "name": ["  alice   smith ", "ALICE   SMITH", "  Bob "],
            "price": ["$1,200.50", "€ 500", " 42 "],
        }
    )

    for step in (
        RecipeStep(step_id="1", fix_type="trim", column="name"),
        RecipeStep(step_id="2", fix_type="collapse_spaces", column="name"),
        RecipeStep(step_id="3", fix_type="change_case", column="name", params={"case": "lower"}),
        RecipeStep(step_id="4", fix_type="change_case", column="name", params={"case": "upper"}),
        RecipeStep(step_id="5", fix_type="change_case", column="name", params={"case": "title"}),
        RecipeStep(step_id="6", fix_type="strip_symbols", column="price"),
        RecipeStep(
            step_id="7",
            fix_type="standardize_categories",
            column="name",
            params={"mapping": {"alice   smith": "Alice Smith"}, "case_insensitive": True},
        ),
    ):
        p_out, s_out = _run_both(df, step, sort_by=["id"])
        assert p_out.to_dicts() == s_out.to_dicts(), f"Mismatch for {step.fix_type}"

    # Verify fuzzy/case/space recommendations for standardize_categories
    reg = default_registry()
    cat_col = ColumnProfile(
        name="country",
        data_type="Utf8",
        row_count=100,
        top_values=[
            ValueCount(value="United States", count=50),
            ValueCount(value="united  states", count=10),
            ValueCount(value="Untied States", count=2),
        ],
    )
    rec = reg.get("standardize_categories").recommend(cat_col)
    assert rec["applicable"] is True
    assert rec["params"]["mapping"]["united  states"] == "United States"
    assert rec["params"]["mapping"]["Untied States"] == "United States"


@pytest.mark.unit
def test_cast_type_locale_policies_and_leading_zeros() -> None:
    reg = default_registry()
    handler = reg.get("cast_type")

    # Leading zeros warning
    zip_col = ColumnProfile(
        name="zip",
        data_type="Utf8",
        row_count=10,
        top_values=[ValueCount(value="00123", count=5), ValueCount(value="10001", count=5)],
    )
    resolved = handler.resolve(
        RecipeStep(
            step_id="1",
            fix_type="cast_type",
            column="zip",
            params={"target_type": "int", "on_error": "null"},
        ),
        _make_profile([zip_col]),
    )
    assert any("leading zeros" in w.lower() for w in resolved.params["warnings"])

    # Locale numbers, accounting negatives, percentages, scientific notation
    df = pl.DataFrame(
        {
            "id": [1, 2, 3, 4, 5, 6],
            "val": ["1,234.56", "1.234,56", "(123)", "12%", "1.5e3", "bad"],
        }
    )
    step_null = RecipeStep(
        step_id="1",
        fix_type="cast_type",
        column="val",
        params={"target_type": "float", "on_error": "null", "locale": "auto"},
    )
    p_out, s_out = _run_both(df, step_null, sort_by=["id"])
    assert p_out["val"].to_list() == pytest.approx([1234.56, 1234.56, -123.0, 0.12, 1500.0, None])
    assert s_out["val"].to_list() == pytest.approx([1234.56, 1234.56, -123.0, 0.12, 1500.0, None])

    # on_error="keep"
    step_keep = RecipeStep(
        step_id="2",
        fix_type="cast_type",
        column="val",
        params={"target_type": "float", "on_error": "keep", "locale": "auto"},
    )
    p_keep, s_keep = _run_both(df, step_keep, sort_by=["id"])
    assert p_keep["val"].to_list()[-1] == "bad"
    assert s_keep["val"].to_list()[-1] == "bad"

    # on_error="fail"
    step_fail = RecipeStep(
        step_id="3",
        fix_type="cast_type",
        column="val",
        params={"target_type": "float", "on_error": "fail"},
    )
    with pytest.raises(AppError) as exc_info:
        apply_polars_step(df.lazy(), step_fail).collect()
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_clip_outliers_equivalence() -> None:
    reg = default_registry()
    col = ColumnProfile(name="x", data_type="Float64", row_count=10, p25=10.0, p75=20.0)
    step = reg.get("clip_outliers").resolve(
        RecipeStep(
            step_id="1", fix_type="clip_outliers", column="x", params={"method": "iqr", "k": 1.5}
        ),
        _make_profile([col]),
    )
    assert step.params["lower"] == -5.0
    assert step.params["upper"] == 35.0

    df = pl.DataFrame({"id": [1, 2, 3, 4], "x": [-100.0, 15.0, 50.0, None]})
    p_out, s_out = _run_both(df, step, sort_by=["id"])
    assert p_out["x"].to_list() == [-5.0, 15.0, 35.0, None]
    assert s_out["x"].to_list() == [-5.0, 15.0, 35.0, None]

    # Z-score clipping + handler applicability/recommendations
    z_col = ColumnProfile(name="x", data_type="Float64", row_count=10, mean=10.0, std=2.0)
    z_step = reg.get("clip_outliers").resolve(
        RecipeStep(
            step_id="2", fix_type="clip_outliers", column="x", params={"method": "zscore", "k": 2.0}
        ),
        _make_profile([z_col]),
    )
    assert z_step.params["lower"] == 6.0
    assert z_step.params["upper"] == 14.0

    # Bool cast equivalence
    b_df = pl.DataFrame({"id": [1, 2, 3], "flag": ["yes", "0", "maybe"]})
    b_step = RecipeStep(
        step_id="3", fix_type="cast_type", column="flag", params={"target_type": "bool"}
    )
    pb, sb = _run_both(b_df, b_step, sort_by=["id"])
    assert pb["flag"].to_list() == [True, False, None]
    assert sb["flag"].to_list() == [True, False, None]


@pytest.mark.unit
def test_normalize_dates_ambiguity_two_digit_tz_and_fill_dates() -> None:
    # Ambiguous dd/mm vs mm/dd refused
    amb_df = pl.DataFrame({"id": [1, 2], "d": ["01/02/2024", "03/04/2024"]})
    with pytest.raises(AppError) as exc_info:
        apply_polars_step(
            amb_df.lazy(),
            RecipeStep(step_id="1", fix_type="normalize_dates", column="d"),
        ).collect()
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    # Dominant dd/mm inferred + two-digit year
    dom_df = pl.DataFrame({"id": [1, 2], "d": ["25/01/2024", "05/02/24"]})
    p_dom = apply_polars_step(
        dom_df.lazy(),
        RecipeStep(step_id="1", fix_type="normalize_dates", column="d"),
    ).collect()
    assert p_dom["d"].to_list() == ["2024-01-25", "2024-02-05"]

    # Explicit format equivalence with DuckDB
    fmt_df = pl.DataFrame({"id": [1, 2], "d": ["25/01/2024", "05/02/2024"]})
    fmt_step = RecipeStep(
        step_id="1",
        fix_type="normalize_dates",
        column="d",
        params={"format": "%d/%m/%Y", "output_format": "%Y-%m-%d"},
    )
    p_fmt, s_fmt = _run_both(fmt_df, fmt_step, sort_by=["id"])
    assert p_fmt["d"].to_list() == ["2024-01-25", "2024-02-05"]
    assert s_fmt["d"].to_list() == ["2024-01-25", "2024-02-05"]

    # Timezone normalization
    tz_df = pl.DataFrame({"id": [1], "d": ["2024-01-15T10:30:00+05:30"]})
    tz_out = apply_polars_step(
        tz_df.lazy(),
        RecipeStep(
            step_id="1",
            fix_type="normalize_dates",
            column="d",
            params={"target_tz": "UTC", "output_format": "%Y-%m-%dT%H:%M:%SZ"},
        ),
    ).collect()
    assert tz_out["d"].to_list() == ["2024-01-15T05:00:00Z"]

    # fill_dates default, ffill, bfill equivalence
    fill_df = pl.DataFrame({"id": [1, 2, 3, 4], "d": ["2024-01-01", None, None, "2024-01-04"]})
    for strategy, expected in (
        ("default", ["2024-01-01", "2024-01-02", "2024-01-02", "2024-01-04"]),
        ("ffill", ["2024-01-01", "2024-01-01", "2024-01-01", "2024-01-04"]),
        ("bfill", ["2024-01-01", "2024-01-04", "2024-01-04", "2024-01-04"]),
    ):
        params = (
            {"strategy": "default", "default_value": "2024-01-02"}
            if strategy == "default"
            else {"strategy": strategy, "order_by": ["id"]}
        )
        p_f, s_f = _run_both(
            fill_df,
            RecipeStep(step_id="1", fix_type="fill_dates", column="d", params=params),
            sort_by=["id"],
        )
        assert p_f["d"].to_list() == expected
        assert s_f["d"].to_list() == expected
