"""Pure Polars step execution for all 14 remediation FixHandlers."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import polars as pl

from dq.contracts.models import Recipe, RecipeStep
from dq.platform.errors import validation_error

_AMBIGUOUS_SLASH_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})[/-](\d{2,4})$")
_MAX_MONTH = 12


def _clean_numeric_str_expr(col_expr: pl.Expr, locale: str = "auto") -> pl.Expr:
    """Normalize accounting negatives, spaces, and locale thousand/decimal separators."""
    s = col_expr.cast(pl.String).str.strip_chars()
    is_paren = s.str.starts_with("(") & s.str.ends_with(")")
    s = pl.when(is_paren).then(pl.lit("-") + s.str.slice(1, s.str.len_chars() - 2)).otherwise(s)
    s = s.str.replace_all(" ", "", literal=True)

    if locale == "eu":
        return s.str.replace_all(".", "", literal=True).str.replace_all(",", ".", literal=True)
    if locale == "us":
        return s.str.replace_all(",", "", literal=True)

    has_dot = s.str.contains(".", literal=True)
    has_comma = s.str.contains(",", literal=True)
    is_eu_both = has_dot & has_comma & s.str.contains(r"\.[^,]*,[^.]*$")
    is_us_thousands_only = (~has_dot) & has_comma & s.str.contains(r"^-?\d{1,3}(,\d{3})+(\s*%)?$")
    is_eu_comma_only = (~has_dot) & has_comma & (~is_us_thousands_only)

    return (
        pl.when(is_eu_both | is_eu_comma_only)
        .then(s.str.replace_all(".", "", literal=True).str.replace_all(",", ".", literal=True))
        .otherwise(s.str.replace_all(",", "", literal=True))
    )


def _parse_and_normalize_date_value(
    val: Any,
    *,
    fmt: str | None,
    dayfirst: bool | None,
    target_tz: str,
    output_format: str,
) -> str | None:
    """Parse a single date/datetime value and format it deterministically."""
    if val is None:
        return None
    if isinstance(val, datetime):
        dt = val.astimezone(ZoneInfo(target_tz)) if val.tzinfo is not None else val
        return dt.strftime(output_format)

    s = str(val).strip()
    if not s:
        return None

    parsed_dt: datetime | None = None
    if fmt and fmt != "iso":
        parsed_dt = datetime.strptime(s, fmt)
    else:
        iso_candidate = s[:-1] + "+00:00" if s.endswith("Z") else s
        try:
            parsed_dt = datetime.fromisoformat(iso_candidate)
        except ValueError:
            candidate_fmts = (
                ["%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y"]
                if dayfirst
                else ["%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y", "%m-%d-%y"]
            )
            for cf in [*candidate_fmts, "%Y-%m-%d", "%Y/%m/%d"]:
                try:
                    parsed_dt = datetime.strptime(s, cf)
                    break
                except ValueError:
                    continue

    if parsed_dt is None:
        return None
    if parsed_dt.tzinfo is not None:
        parsed_dt = parsed_dt.astimezone(ZoneInfo(target_tz))
    return parsed_dt.strftime(output_format)


def detect_date_ambiguity(
    values: list[str], *, dayfirst: bool | None, fmt: str | None
) -> bool | None:
    """Infer ``dayfirst`` from non-ambiguous slash/dash dates or raise if ambiguous."""
    if fmt is not None or dayfirst is not None:
        return dayfirst

    dd_mm_hits = 0
    mm_dd_hits = 0
    ambiguous_hits = 0
    for raw in values:
        m = _AMBIGUOUS_SLASH_RE.match(raw.strip())
        if not m:
            continue
        p1, p2 = int(m.group(1)), int(m.group(2))
        if p1 > _MAX_MONTH and p2 <= _MAX_MONTH:
            dd_mm_hits += 1
        elif p2 > _MAX_MONTH and p1 <= _MAX_MONTH:
            mm_dd_hits += 1
        elif p1 <= _MAX_MONTH and p2 <= _MAX_MONTH and p1 != p2:
            ambiguous_hits += 1

    if dd_mm_hits > 0 and mm_dd_hits == 0:
        return True
    if mm_dd_hits > 0 and dd_mm_hits == 0:
        return False
    if ambiguous_hits > 0 or (dd_mm_hits > 0 and mm_dd_hits > 0):
        raise validation_error(
            "Ambiguous date format (dd/mm vs mm/dd); specify dayfirst or explicit format",
            {"dd_mm_hits": dd_mm_hits, "mm_dd_hits": mm_dd_hits, "ambiguous_hits": ambiguous_hits},
        )
    return False


def _require_col(step: RecipeStep) -> str:
    if step.column is None:
        raise validation_error(
            f"Step {step.fix_type!r} requires a column", {"fix_type": step.fix_type}
        )
    return step.column


def _apply_drop_null_rows(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    target_cols = step.params.get("columns") or ([step.column] if step.column else None)
    return frame.drop_nulls(subset=target_cols)


def _apply_dedupe(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    p = step.params
    schema_names = frame.collect_schema().names()
    subset: list[str] = p.get("subset") or ([step.column] if step.column else schema_names)
    keep: Any = p.get("keep", "first")
    ci = bool(p.get("case_insensitive", False))
    order_by: list[str] = p.get("order_by") or []
    lf = frame.sort(order_by) if order_by else frame
    if ci:
        temp_cols: list[str] = []
        exprs: list[pl.Expr] = []
        for idx, sc in enumerate(subset):
            tc = f"__dq_ci_{idx}_{sc}"
            temp_cols.append(tc)
            exprs.append(pl.col(sc).cast(pl.String).str.to_lowercase().alias(tc))
        return (
            lf.with_columns(exprs)
            .unique(subset=temp_cols, keep=keep, maintain_order=True)
            .drop(temp_cols)
        )
    return lf.unique(subset=subset, keep=keep, maintain_order=True)


def _apply_impute_numeric(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    val = step.params.get("resolved_value", step.params.get("value", 0))
    cast_policy = step.params.get("cast_policy", "float")
    expr = pl.col(col)
    if isinstance(val, float) and cast_policy == "float":
        expr = expr.cast(pl.Float64)
    return frame.with_columns(expr.fill_null(val).alias(col))


def _apply_impute_text(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    val = step.params.get("resolved_value", step.params.get("value", "Not available"))
    return frame.with_columns(pl.col(col).cast(pl.String).fill_null(str(val)).alias(col))


def _apply_replace_invalid(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    p = step.params
    replacement = p.get("replacement")
    conds: list[pl.Expr] = []
    invalid_vals = p.get("invalid_values")
    if isinstance(invalid_vals, list) and invalid_vals:
        conds.append(pl.col(col).cast(pl.String).is_in([str(v) for v in invalid_vals]))
    regex = p.get("regex")
    if isinstance(regex, str) and regex:
        conds.append(~pl.col(col).cast(pl.String).str.contains(regex))
    invalid_regex = p.get("invalid_regex")
    if isinstance(invalid_regex, str) and invalid_regex:
        conds.append(pl.col(col).cast(pl.String).str.contains(invalid_regex))
    if p.get("min") is not None:
        conds.append(pl.col(col) < p["min"])
    if p.get("max") is not None:
        conds.append(pl.col(col) > p["max"])
    if not conds:
        return frame
    combined = conds[0]
    for c in conds[1:]:
        combined = combined | c
    rep_expr = pl.lit(None) if replacement is None else pl.lit(replacement)
    return frame.with_columns(pl.when(combined).then(rep_expr).otherwise(pl.col(col)).alias(col))


def _apply_trim(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    return frame.with_columns(pl.col(col).cast(pl.String).str.strip_chars().alias(col))


def _apply_collapse_spaces(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    return frame.with_columns(
        pl.col(col).cast(pl.String).str.replace_all(r"\s+", " ").str.strip_chars().alias(col)
    )


def _apply_change_case(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    case = step.params.get("case", "lower")
    s_expr = pl.col(col).cast(pl.String)
    if case == "upper":
        out = s_expr.str.to_uppercase()
    elif case == "title":
        out = s_expr.str.to_titlecase()
    else:
        out = s_expr.str.to_lowercase()
    return frame.with_columns(out.alias(col))


def _apply_standardize_categories(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    mapping: dict[str, str] = step.params.get("mapping", {})
    if not mapping:
        return frame
    if step.params.get("case_insensitive", False):
        norm_map = {k.lower().strip(): v for k, v in mapping.items()}
        key_expr = pl.col(col).cast(pl.String).str.strip_chars().str.to_lowercase()
        return frame.with_columns(
            pl.when(key_expr.is_in(list(norm_map.keys())))
            .then(key_expr.replace(norm_map))
            .otherwise(pl.col(col).cast(pl.String))
            .alias(col)
        )
    return frame.with_columns(pl.col(col).cast(pl.String).replace(mapping).alias(col))


def _apply_strip_symbols(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    symbols: list[str] = step.params.get("symbols", ["$", "€", "£", "¥", ","])
    expr = pl.col(col).cast(pl.String)
    for sym in symbols:
        expr = expr.str.replace_all(sym, "", literal=True)
    return frame.with_columns(expr.str.strip_chars().alias(col))


def _apply_clip_outliers(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    lower = step.params.get("lower")
    upper = step.params.get("upper")
    expr = pl.col(col)
    if lower is not None:
        expr = pl.when(expr < lower).then(lower).otherwise(expr)
    if upper is not None:
        expr = pl.when(expr > upper).then(upper).otherwise(expr)
    return frame.with_columns(expr.alias(col))


def _apply_cast_type(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    target_type = step.params.get("target_type", "str")
    on_error = step.params.get("on_error", "null")
    locale = step.params.get("locale", "auto")

    if target_type == "str":
        return frame.with_columns(pl.col(col).cast(pl.String).alias(col))

    if target_type == "bool":
        norm = pl.col(col).cast(pl.String).str.strip_chars().str.to_lowercase()
        casted: pl.Expr = (
            pl.when(norm.is_in(["true", "1", "yes", "t", "y"]))
            .then(pl.lit(True))
            .when(norm.is_in(["false", "0", "no", "f", "n"]))
            .then(pl.lit(False))
            .otherwise(pl.lit(None, dtype=pl.Boolean))
        )
    else:
        cleaned = _clean_numeric_str_expr(pl.col(col), locale=locale)
        is_pct = cleaned.str.ends_with("%")
        no_pct = (
            pl.when(is_pct)
            .then(cleaned.str.slice(0, cleaned.str.len_chars() - 1))
            .otherwise(cleaned)
        )
        if target_type == "int":
            casted = no_pct.cast(pl.Int64, strict=False)
        else:
            raw_num = no_pct.cast(pl.Float64, strict=False)
            casted = pl.when(is_pct).then(raw_num / 100.0).otherwise(raw_num)

    if on_error == "fail":
        df = frame.collect()
        check_df = df.select(
            pl.col(col).is_not_null().alias("_was_nn"),
            casted.is_null().alias("_now_null"),
        )
        failed_count = check_df.filter(pl.col("_was_nn") & pl.col("_now_null")).height
        if failed_count > 0:
            raise validation_error(
                f"cast_type failed on {failed_count} value(s) in column {col!r}",
                {"column": col, "target_type": target_type, "failed_count": failed_count},
            )
        return df.with_columns(casted.alias(col)).lazy()

    if on_error == "keep":
        return frame.with_columns(
            pl.coalesce([casted.cast(pl.String), pl.col(col).cast(pl.String)]).alias(col)
        )
    return frame.with_columns(casted.alias(col))


def _apply_normalize_dates(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    p = step.params
    fmt = p.get("resolved_format") or p.get("format")
    dayfirst = p.get("dayfirst")
    target_tz = p.get("target_tz", "UTC")
    output_format = p.get("output_format", "%Y-%m-%d")

    df = frame.collect()
    raw_vals = [str(v) for v in df[col].drop_nulls().to_list()]
    resolved_dayfirst = detect_date_ambiguity(raw_vals, dayfirst=dayfirst, fmt=fmt)

    return df.with_columns(
        pl.col(col)
        .map_elements(
            lambda v: _parse_and_normalize_date_value(
                v,
                fmt=fmt,
                dayfirst=resolved_dayfirst,
                target_tz=target_tz,
                output_format=output_format,
            ),
            return_dtype=pl.String,
        )
        .alias(col)
    ).lazy()


def _apply_fill_dates(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    col = _require_col(step)
    strategy = step.params.get("strategy", "default")
    if strategy == "default":
        default_val = step.params.get("resolved_value", step.params.get("default_value"))
        return frame.with_columns(pl.col(col).fill_null(default_val).alias(col))
    order_by = step.params.get("order_by") or []
    lf = frame.sort(order_by) if order_by else frame
    if strategy == "ffill":
        return lf.with_columns(pl.col(col).forward_fill().alias(col))
    if strategy == "bfill":
        return lf.with_columns(pl.col(col).backward_fill().alias(col))
    raise validation_error(f"Unknown fill_dates strategy: {strategy!r}")


_POLARS_HANDLERS: dict[str, Callable[[pl.LazyFrame, RecipeStep], pl.LazyFrame]] = {
    "drop_null_rows": _apply_drop_null_rows,
    "dedupe": _apply_dedupe,
    "impute_numeric": _apply_impute_numeric,
    "impute_text": _apply_impute_text,
    "replace_invalid": _apply_replace_invalid,
    "trim": _apply_trim,
    "collapse_spaces": _apply_collapse_spaces,
    "change_case": _apply_change_case,
    "standardize_categories": _apply_standardize_categories,
    "strip_symbols": _apply_strip_symbols,
    "clip_outliers": _apply_clip_outliers,
    "cast_type": _apply_cast_type,
    "normalize_dates": _apply_normalize_dates,
    "fill_dates": _apply_fill_dates,
}


def apply_polars_step(frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
    """Apply a single ``RecipeStep`` to a ``pl.LazyFrame``."""
    fn = _POLARS_HANDLERS.get(step.fix_type)
    if fn is None:
        raise validation_error(f"Unknown fix_type: {step.fix_type!r}", {"fix_type": step.fix_type})
    return fn(frame, step)


def compile_recipe_polars(frame: pl.LazyFrame, recipe: Recipe) -> pl.LazyFrame:
    """Apply all steps of ``recipe`` sequentially to a ``pl.LazyFrame``."""
    current = frame
    for step in recipe.steps:
        current = apply_polars_step(current, step)
    return current
