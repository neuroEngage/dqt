"""Pure sqlglot AST builders for all 14 FixHandlers and flat SQL recipe compilation."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from sqlglot import exp

from dq.contracts.models import Recipe, RecipeStep
from dq.platform.errors import validation_error


def _col(name: str) -> exp.Column:
    return exp.column(name, quoted=True)


def _lit(val: Any) -> exp.Expression:
    if val is None:
        return exp.Null()
    if isinstance(val, bool):
        return exp.Boolean(this=val)
    if isinstance(val, (int, float)):
        return exp.Literal.number(val)
    return exp.Literal.string(str(val))


def _cast(expr: exp.Expression, sql_type: str) -> exp.Expression:
    return exp.Cast(this=expr, to=exp.DataType.build(sql_type))


def _try_cast(expr: exp.Expression, sql_type: str) -> exp.Expression:
    return exp.TryCast(this=expr, to=exp.DataType.build(sql_type))


def _trim(expr: exp.Expression) -> exp.Expression:
    return exp.Trim(this=expr)


def _replace(expr: exp.Expression, old: str, new: str) -> exp.Expression:
    return exp.Anonymous(
        this="REPLACE",
        expressions=[expr, exp.Literal.string(old), exp.Literal.string(new)],
    )


def _numeric_clean_expr(expr: exp.Expression, locale: str = "auto") -> exp.Expression:
    """Build SQL expression that normalizes locale numbers, (123), and percentages."""
    s = _trim(_cast(expr, "VARCHAR"))
    is_paren = exp.And(
        this=exp.Anonymous(this="STARTS_WITH", expressions=[s, exp.Literal.string("(")]),
        expression=exp.Anonymous(this="ENDS_WITH", expressions=[s, exp.Literal.string(")")]),
    )
    inner = exp.Substring(
        this=s,
        start=exp.Literal.number(2),
        length=exp.Sub(this=exp.Length(this=s), expression=exp.Literal.number(2)),
    )
    unparen = exp.Case(
        ifs=[exp.If(this=is_paren, true=exp.Concat(expressions=[exp.Literal.string("-"), inner]))],
        default=s,
    )
    no_space = _replace(unparen, " ", "")

    if locale == "eu":
        return _replace(_replace(no_space, ".", ""), ",", ".")
    if locale == "us":
        return _replace(no_space, ",", "")

    has_dot = exp.GT(
        this=exp.StrPosition(this=no_space, substr=exp.Literal.string(".")),
        expression=exp.Literal.number(0),
    )
    has_comma = exp.GT(
        this=exp.StrPosition(this=no_space, substr=exp.Literal.string(",")),
        expression=exp.Literal.number(0),
    )
    is_eu_both = exp.And(
        this=exp.And(this=has_dot, expression=has_comma),
        expression=exp.GT(
            this=exp.StrPosition(
                this=exp.Anonymous(this="REVERSE", expressions=[no_space]),
                substr=exp.Literal.string("."),
            ),
            expression=exp.StrPosition(
                this=exp.Anonymous(this="REVERSE", expressions=[no_space]),
                substr=exp.Literal.string(","),
            ),
        ),
    )
    is_eu_comma_only = exp.And(
        this=exp.Not(this=has_dot),
        expression=exp.And(
            this=has_comma,
            expression=exp.Not(
                this=exp.RegexpLike(
                    this=_replace(no_space, "%", ""),
                    expression=exp.Literal.string(r"^-?\d{1,3}(,\d{3})+$"),
                )
            ),
        ),
    )
    return exp.Case(
        ifs=[
            exp.If(
                this=exp.Or(this=is_eu_both, expression=is_eu_comma_only),
                true=_replace(_replace(no_space, ".", ""), ",", "."),
            ),
        ],
        default=_replace(no_space, ",", ""),
    )


def _sql_impute_numeric(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    val = p.get("resolved_value", p.get("value", 0))
    cast_policy = p.get("cast_policy", "float")
    base = _cast(cur, "DOUBLE") if isinstance(val, float) and cast_policy == "float" else cur
    return exp.Coalesce(this=base, expressions=[_lit(val)])


def _sql_impute_text(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    val = p.get("resolved_value", p.get("value", "Not available"))
    return exp.Coalesce(this=cur, expressions=[_lit(val)])


def _sql_replace_invalid(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    replacement = p.get("replacement")
    conds: list[exp.Expression] = []
    invalid_vals = p.get("invalid_values")
    if isinstance(invalid_vals, list) and invalid_vals:
        conds.append(
            exp.In(
                this=_cast(cur, "VARCHAR"),
                expressions=[_lit(str(v)) for v in invalid_vals],
            )
        )
    if isinstance(p.get("regex"), str) and p["regex"]:
        conds.append(
            exp.Not(
                this=exp.RegexpLike(
                    this=_cast(cur, "VARCHAR"),
                    expression=exp.Literal.string(p["regex"]),
                )
            )
        )
    if isinstance(p.get("invalid_regex"), str) and p["invalid_regex"]:
        conds.append(
            exp.RegexpLike(
                this=_cast(cur, "VARCHAR"),
                expression=exp.Literal.string(p["invalid_regex"]),
            )
        )
    if p.get("min") is not None:
        conds.append(exp.LT(this=cur, expression=_lit(p["min"])))
    if p.get("max") is not None:
        conds.append(exp.GT(this=cur, expression=_lit(p["max"])))
    if not conds:
        return cur
    combined = conds[0]
    for c in conds[1:]:
        combined = exp.Or(this=combined, expression=c)
    return exp.Case(ifs=[exp.If(this=combined, true=_lit(replacement))], default=cur)


def _sql_trim(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    del step
    return _trim(cur)


def _sql_collapse_spaces(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    del step
    return _trim(
        exp.RegexpReplace(
            this=cur,
            expression=exp.Literal.string(r"\s+"),
            replacement=exp.Literal.string(" "),
            modifiers=exp.Literal.string("g"),
        )
    )


def _sql_change_case(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    case = step.params.get("case", "lower")
    if case == "upper":
        return exp.Upper(this=cur)
    if case == "title":
        return exp.Initcap(this=cur)
    return exp.Lower(this=cur)


def _sql_standardize_categories(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    mapping: dict[str, str] = step.params.get("mapping", {})
    if not mapping:
        return cur
    ci = bool(step.params.get("case_insensitive", False))
    target = exp.Lower(this=_trim(cur)) if ci else cur
    ifs = [
        exp.If(
            this=exp.EQ(this=target, expression=_lit(k.lower().strip() if ci else k)),
            true=_lit(v),
        )
        for k, v in mapping.items()
    ]
    return exp.Case(ifs=ifs, default=cur)


def _sql_strip_symbols(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    symbols: list[str] = step.params.get("symbols", ["$", "€", "£", "¥", ","])
    expr = _cast(cur, "VARCHAR")
    for sym in symbols:
        expr = _replace(expr, sym, "")
    return _trim(expr)


def _sql_clip_outliers(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    lower = step.params.get("lower")
    upper = step.params.get("upper")
    ifs: list[exp.If] = []
    if lower is not None:
        ifs.append(exp.If(this=exp.LT(this=cur, expression=_lit(lower)), true=_lit(lower)))
    if upper is not None:
        ifs.append(exp.If(this=exp.GT(this=cur, expression=_lit(upper)), true=_lit(upper)))
    if not ifs:
        return cur
    return exp.Case(ifs=ifs, default=cur)


def _sql_cast_type(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    target_type = p.get("target_type", "str")
    locale = p.get("locale", "auto")
    on_error = p.get("on_error", "null")
    if target_type == "str":
        return _cast(cur, "VARCHAR")
    if target_type == "bool":
        norm = exp.Lower(this=_trim(_cast(cur, "VARCHAR")))
        return exp.Case(
            ifs=[
                exp.If(
                    this=exp.In(
                        this=norm,
                        expressions=[_lit(v) for v in ("true", "1", "yes", "t", "y")],
                    ),
                    true=exp.Boolean(this=True),
                ),
                exp.If(
                    this=exp.In(
                        this=norm,
                        expressions=[_lit(v) for v in ("false", "0", "no", "f", "n")],
                    ),
                    true=exp.Boolean(this=False),
                ),
            ],
            default=exp.Null(),
        )

    cleaned = _numeric_clean_expr(cur, locale=locale)
    is_pct = exp.Anonymous(this="ENDS_WITH", expressions=[cleaned, exp.Literal.string("%")])
    no_pct = exp.Case(
        ifs=[
            exp.If(
                this=is_pct,
                true=exp.Substring(
                    this=cleaned,
                    start=exp.Literal.number(1),
                    length=exp.Sub(this=exp.Length(this=cleaned), expression=exp.Literal.number(1)),
                ),
            )
        ],
        default=cleaned,
    )
    if target_type == "float":
        raw_num = _try_cast(no_pct, "DOUBLE")
        casted: exp.Expression = exp.Case(
            ifs=[
                exp.If(
                    this=is_pct,
                    true=exp.Div(this=raw_num, expression=exp.Literal.number(100.0)),
                )
            ],
            default=raw_num,
        )
    else:
        casted = _try_cast(no_pct, "BIGINT")

    if on_error == "keep":
        return exp.Coalesce(this=_cast(casted, "VARCHAR"), expressions=[_cast(cur, "VARCHAR")])
    return casted


def _sql_normalize_dates(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    fmt = p.get("resolved_format") or p.get("format")
    dayfirst = p.get("dayfirst")
    s = _trim(_cast(cur, "VARCHAR"))
    if fmt and fmt != "iso":
        parsed: exp.Expression = exp.Anonymous(
            this="TRY_STRPTIME", expressions=[s, exp.Literal.string(fmt)]
        )
    else:
        slash_fmt = "%d/%m/%Y" if dayfirst else "%m/%d/%Y"
        slash_fmt_2y = "%d/%m/%y" if dayfirst else "%m/%d/%y"
        parsed = exp.Coalesce(
            this=_try_cast(s, "TIMESTAMP"),
            expressions=[
                exp.Anonymous(this="TRY_STRPTIME", expressions=[s, exp.Literal.string("%Y-%m-%d")]),
                exp.Anonymous(this="TRY_STRPTIME", expressions=[s, exp.Literal.string(slash_fmt)]),
                exp.Anonymous(
                    this="TRY_STRPTIME", expressions=[s, exp.Literal.string(slash_fmt_2y)]
                ),
            ],
        )
    out_fmt = p.get("output_format", "%Y-%m-%d")
    return exp.Anonymous(this="STRFTIME", expressions=[parsed, exp.Literal.string(out_fmt)])


def _sql_fill_dates(step: RecipeStep, cur: exp.Expression) -> exp.Expression:
    p = step.params
    strategy = p.get("strategy", "default")
    if strategy == "default":
        default_val = p.get("resolved_value", p.get("default_value"))
        return exp.Coalesce(this=cur, expressions=[_lit(default_val)])
    order_by = p.get("order_by") or []
    order_exprs = [exp.Ordered(this=_col(c)) for c in order_by] if order_by else []
    if strategy == "ffill":
        win_fn: exp.Expression = exp.IgnoreNulls(this=exp.LastValue(this=cur))
        frame = exp.WindowSpec(
            kind="ROWS", start="UNBOUNDED", start_side="PRECEDING", end="CURRENT ROW"
        )
    else:
        win_fn = exp.IgnoreNulls(this=exp.FirstValue(this=cur))
        frame = exp.WindowSpec(
            kind="ROWS", start="CURRENT ROW", end="UNBOUNDED", end_side="FOLLOWING"
        )
    return exp.Window(
        this=win_fn,
        order=exp.Order(expressions=order_exprs) if order_exprs else None,
        spec=frame,
    )


_SQL_COLUMN_BUILDERS: dict[str, Callable[[RecipeStep, exp.Expression], exp.Expression]] = {
    "impute_numeric": _sql_impute_numeric,
    "impute_text": _sql_impute_text,
    "replace_invalid": _sql_replace_invalid,
    "trim": _sql_trim,
    "collapse_spaces": _sql_collapse_spaces,
    "change_case": _sql_change_case,
    "standardize_categories": _sql_standardize_categories,
    "strip_symbols": _sql_strip_symbols,
    "clip_outliers": _sql_clip_outliers,
    "cast_type": _sql_cast_type,
    "normalize_dates": _sql_normalize_dates,
    "fill_dates": _sql_fill_dates,
}


def build_column_expr(step: RecipeStep, current_expr: exp.Expression) -> exp.Expression:
    """Build the SQL expression for a single column-transforming ``RecipeStep``."""
    builder = _SQL_COLUMN_BUILDERS.get(step.fix_type)
    if builder is None:
        raise validation_error(
            f"Unsupported SQL column transform: {step.fix_type!r}",
            {"fix_type": step.fix_type},
        )
    return builder(step, current_expr)


def _build_dedupe_select(
    step: RecipeStep,
    source_expr: exp.Expression,
    columns: Sequence[str],
) -> exp.Select:
    """Build a SELECT with ROW_NUMBER() window filtering for dedupe."""
    p = step.params
    subset: list[str] = p.get("subset") or ([step.column] if step.column else list(columns))
    keep = p.get("keep", "first")
    ci = bool(p.get("case_insensitive", False))
    order_by: list[str] = p.get("order_by") or []

    partition_exprs = [exp.Lower(this=_cast(_col(c), "VARCHAR")) if ci else _col(c) for c in subset]
    if order_by:
        order_exprs = [exp.Ordered(this=_col(c), desc=(keep == "last")) for c in order_by]
    else:
        order_exprs = [exp.Ordered(this=exp.Literal.number(1), desc=(keep == "last"))]

    rn_expr = exp.Window(
        this=exp.Anonymous(this="ROW_NUMBER", expressions=[]),
        partition_by=partition_exprs,
        order=exp.Order(expressions=order_exprs),
    ).as_("_dq_rn", quoted=True)

    inner_select = exp.select(*[_col(c) for c in columns], rn_expr).from_(source_expr)
    sub = inner_select.subquery(alias="_dq_dedupe")
    return (
        exp.select(*[_col(c) for c in columns])
        .from_(sub)
        .where(exp.EQ(this=_col("_dq_rn"), expression=exp.Literal.number(1)))
    )


def step_to_select(
    step: RecipeStep,
    relation: exp.Expression,
    columns: Sequence[str],
) -> exp.Select:
    """Compile a single ``RecipeStep`` into a ``sqlglot.exp.Select``."""
    return compile_recipe_sql(Recipe(steps=[step]), relation, columns)


def compile_recipe_sql(
    recipe: Recipe,
    relation: exp.Expression,
    columns: Sequence[str],
) -> exp.Select:
    """Compile a full ``Recipe`` into SQL **flatly** without nested-subquery blow-up.

    Consecutive column transforms compose inline on the same ``SELECT`` projection.
    ``drop_null_rows`` attaches inline ``WHERE`` predicates over the current
    column expressions. A subquery boundary is introduced *only* when ``dedupe``
    (window filter) or a window-based ``fill_dates`` requires it.
    """
    col_list = list(columns)
    current_from: exp.Expression = relation
    col_exprs: dict[str, exp.Expression] = {c: _col(c) for c in col_list}
    where_preds: list[exp.Expression] = []
    has_window_expr = False

    def _flush_to_subquery(alias: str) -> None:
        nonlocal current_from, col_exprs, where_preds, has_window_expr
        projections = [
            col_exprs[c].as_(c, quoted=True)
            if not isinstance(col_exprs[c], exp.Column) or col_exprs[c].name != c
            else _col(c)
            for c in col_list
        ]
        sel = exp.select(*projections).from_(current_from)
        for wp in where_preds:
            sel = sel.where(wp)
        current_from = sel.subquery(alias=alias)
        col_exprs = {c: _col(c) for c in col_list}
        where_preds = []
        has_window_expr = False

    for idx, step in enumerate(recipe.steps):
        ft = step.fix_type
        if ft == "dedupe":
            if (
                any(
                    not isinstance(col_exprs[c], exp.Column) or col_exprs[c].name != c
                    for c in col_list
                )
                or where_preds
            ):
                _flush_to_subquery(f"_dq_s{idx}")
            dedupe_sel = _build_dedupe_select(step, current_from, col_list)
            current_from = dedupe_sel.subquery(alias=f"_dq_d{idx}")
            col_exprs = {c: _col(c) for c in col_list}
            where_preds = []
            has_window_expr = False
            continue

        if ft == "drop_null_rows":
            if has_window_expr:
                _flush_to_subquery(f"_dq_w{idx}")
            target_cols = step.params.get("columns") or ([step.column] if step.column else col_list)
            for tc in target_cols:
                where_preds.append(exp.Not(this=exp.Is(this=col_exprs[tc], expression=exp.Null())))
            continue

        col_name = step.column
        if col_name is None:
            raise validation_error(
                f"Step {idx} ({ft}) requires a column", {"step_index": idx, "fix_type": ft}
            )
        if ft == "fill_dates" and step.params.get("strategy") in ("ffill", "bfill"):
            if has_window_expr:
                _flush_to_subquery(f"_dq_w{idx}")
            has_window_expr = True
        col_exprs[col_name] = build_column_expr(step, col_exprs[col_name])

    projections = [
        col_exprs[c].as_(c, quoted=True)
        if not isinstance(col_exprs[c], exp.Column) or col_exprs[c].name != c
        else _col(c)
        for c in col_list
    ]
    final_select = exp.select(*projections).from_(current_from)
    for wp in where_preds:
        final_select = final_select.where(wp)
    return final_select
