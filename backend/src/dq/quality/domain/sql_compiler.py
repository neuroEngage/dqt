"""Pure SQL compiler for Rule AST predicates using sqlglot (Postgres dialect) (T4.3).

Generates parameterized/AST-built SQL queries (never string-formatted) that
implement the exact two-valued NULL contract from ARCHITECTURE.md section 5 and
execute identically on both PostgreSQL and DuckDB.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import sqlglot
from sqlglot import exp

from dq.contracts.enums import PredicateOp
from dq.contracts.models import Predicate
from dq.quality.domain.ast import DEFAULT_PLACEHOLDERS, REMEDIATION_SAFE_LABEL

_ZERO_WIDTH_CHARS = ("\u200b", "\u200c", "\u200d", "\ufeff")


_SCHEMA_TABLE_PARTS = 2


def parse_table_expr(relation: str) -> exp.Table:
    """Parse ``'schema.table'`` or ``'table'`` into a quoted ``sqlglot.exp.Table``."""
    parts = relation.split(".", 1)
    if len(parts) == _SCHEMA_TABLE_PARTS:
        return exp.table_(parts[1], db=parts[0], quoted=True)
    return exp.table_(parts[0], quoted=True)


def _col_expr(name: str, alias: str | None = None) -> exp.Column:
    if alias:
        return exp.column(name, table=alias, quoted=True)
    return exp.column(name, quoted=True)


def _cast_text(expr: exp.Expression) -> exp.Cast:
    return exp.Cast(this=expr, to=exp.DataType.build("TEXT"))


def _cast_double(expr: exp.Expression) -> exp.Cast:
    return exp.Cast(this=expr, to=exp.DataType.build("DOUBLE PRECISION"))


def _cast_timestamp(expr: exp.Expression) -> exp.Cast:
    return exp.Cast(this=expr, to=exp.DataType.build("TIMESTAMP"))


def _literal(value: Any) -> exp.Expression:
    if value is None:
        return exp.Null()
    if isinstance(value, bool):
        return exp.Boolean(this=value)
    if isinstance(value, (int, float)):
        return exp.Literal.number(value)
    return exp.Literal.string(str(value))


def _strip_blank_text(col: exp.Expression) -> exp.Expression:
    """Trim whitespace and zero-width characters from a text-cast column."""
    text_expr: exp.Expression = _cast_text(col)
    for zw in _ZERO_WIDTH_CHARS:
        text_expr = exp.Anonymous(
            this="REPLACE",
            expressions=[text_expr, exp.Literal.string(zw), exp.Literal.string("")],
        )
    return exp.Trim(this=text_expr)


def _paren(expr: exp.Expression) -> exp.Paren:
    return exp.Paren(this=expr)


def _null_passes(col: exp.Expression, inner: exp.Expression) -> exp.Expression:
    """Enforce the NULL contract: NULL -> TRUE (not applicable / passes)."""
    return _paren(
        exp.Or(
            this=exp.Is(this=col, expression=exp.Null()),
            expression=exp.Coalesce(this=inner, expressions=[exp.Boolean(this=False)]),
        )
    )


def _not_remediated_or_pass(col: exp.Expression, inner: exp.Expression) -> exp.Expression:
    """Treat the remediation-safe label ('Not available') as passing."""
    is_remediated = exp.EQ(
        this=_cast_text(col),
        expression=exp.Literal.string(REMEDIATION_SAFE_LABEL),
    )
    return _paren(exp.Or(this=is_remediated, expression=_paren(inner)))


def _require_col(col_name: str | None) -> str:
    if col_name is None:
        raise ValueError("Predicate requires a column name")
    return col_name


def _compile_leaf(  # noqa: PLR0911, PLR0912, PLR0915
    pred: Predicate,
    *,
    now: datetime,
    table_alias: str | None = None,
    available_columns: list[str] | None = None,
) -> exp.Expression:
    op = pred.op
    args = pred.args
    col_name = pred.column

    if op == PredicateOp.NOT_NULL:
        col_name = _require_col(col_name)
        return exp.Not(this=exp.Is(this=_col_expr(col_name, table_alias), expression=exp.Null()))

    if op == PredicateOp.NOT_BLANK:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        stripped = _strip_blank_text(c)
        return exp.And(
            this=exp.Not(this=exp.Is(this=c, expression=exp.Null())),
            expression=exp.GT(this=exp.Length(this=stripped), expression=exp.Literal.number(0)),
        )

    if op == PredicateOp.NOT_PLACEHOLDER:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        placeholders = args.get("placeholders") or list(DEFAULT_PLACEHOLDERS)
        case_sensitive = bool(args.get("case_sensitive", False))
        trimmed = _strip_blank_text(c)
        target: exp.Expression = trimmed if case_sensitive else exp.Lower(this=trimmed)
        ph_literals = [exp.Literal.string(p if case_sensitive else p.lower()) for p in placeholders]
        not_in_ph = exp.Not(this=exp.In(this=target, expressions=ph_literals))
        inner = _not_remediated_or_pass(c, not_in_ph)
        return exp.And(
            this=exp.Not(this=exp.Is(this=c, expression=exp.Null())),
            expression=inner,
        )

    if op == PredicateOp.MATCHES_REGEX:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        pattern = str(args["pattern"])
        ci = bool(args.get("case_insensitive", False))
        text_c = _cast_text(c)
        regex_expr: exp.Expression = (
            exp.RegexpILike(this=text_c, expression=exp.Literal.string(pattern))
            if ci
            else exp.RegexpLike(this=text_c, expression=exp.Literal.string(pattern))
        )
        return _null_passes(c, _not_remediated_or_pass(c, regex_expr))

    if op == PredicateOp.IN_SET:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        values = list(args["values"])
        ci = bool(args.get("case_insensitive", False))
        if ci:
            in_expr = exp.In(
                this=exp.Lower(this=_cast_text(c)),
                expressions=[exp.Literal.string(str(v).lower()) for v in values],
            )
        else:
            all_str = all(isinstance(v, str) for v in values)
            target_c: exp.Expression = _cast_text(c) if all_str else c
            in_expr = exp.In(this=target_c, expressions=[_literal(v) for v in values])
        return _null_passes(c, _not_remediated_or_pass(c, in_expr))

    if op == PredicateOp.BETWEEN:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        lo = args.get("min")
        hi = args.get("max")
        parts: list[exp.Expression] = []
        if isinstance(lo, str) or isinstance(hi, str):
            ts_c = _cast_timestamp(c)
            if lo is not None:
                parts.append(exp.GTE(this=ts_c, expression=_cast_timestamp(_literal(lo))))
            if hi is not None:
                parts.append(exp.LTE(this=ts_c, expression=_cast_timestamp(_literal(hi))))
        else:
            num_c = _cast_double(c)
            if lo is not None:
                parts.append(exp.GTE(this=num_c, expression=_literal(lo)))
            if hi is not None:
                parts.append(exp.LTE(this=num_c, expression=_literal(hi)))
        cond = parts[0] if len(parts) == 1 else exp.And(this=parts[0], expression=parts[1])
        return _null_passes(c, cond)

    if op == PredicateOp.LENGTH_BETWEEN:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        lo = args.get("min")
        hi = args.get("max")
        length_expr = exp.Length(this=_cast_text(c))
        parts = []
        if lo is not None:
            parts.append(exp.GTE(this=length_expr, expression=exp.Literal.number(lo)))
        if hi is not None:
            parts.append(exp.LTE(this=length_expr, expression=exp.Literal.number(hi)))
        cond = parts[0] if len(parts) == 1 else exp.And(this=parts[0], expression=parts[1])
        return _null_passes(c, _not_remediated_or_pass(c, cond))

    if op == PredicateOp.UNIQUE:
        cols: list[str] = list(args["columns"]) if args.get("columns") else [col_name or ""]
        ci = bool(args.get("case_insensitive", False))
        col_exprs = [_col_expr(name, table_alias) for name in cols]
        any_null: exp.Expression = exp.Is(this=col_exprs[0], expression=exp.Null())
        for ce in col_exprs[1:]:
            any_null = exp.Or(this=any_null, expression=exp.Is(this=ce, expression=exp.Null()))
        part_exprs: list[exp.Expression] = [
            exp.Lower(this=_cast_text(ce)) if ci else ce for ce in col_exprs
        ]
        win = exp.Window(
            this=exp.Count(this=exp.Star()),
            partition_by=part_exprs,
        )
        return exp.Or(this=any_null, expression=exp.LTE(this=win, expression=exp.Literal.number(1)))

    if op == PredicateOp.NO_DUPLICATE_ROWS:
        cols = list(args.get("columns") or available_columns or [])
        if not cols and col_name:
            cols = [col_name]
        ci = bool(args.get("case_insensitive", False))
        part_exprs = [
            exp.Lower(this=_cast_text(_col_expr(name, table_alias)))
            if ci
            else _col_expr(name, table_alias)
            for name in cols
        ]
        win = exp.Window(
            this=exp.Count(this=exp.Star()),
            partition_by=part_exprs,
        )
        return exp.LTE(this=win, expression=exp.Literal.number(1))

    if op == PredicateOp.FK_EXISTS:
        cols = list(args["columns"]) if args.get("columns") else [col_name or ""]
        ref_table = parse_table_expr(str(args["ref_table"]))
        ref_cols = list(args["ref_columns"])
        ref_alias = "__fk_ref"
        ref_table_aliased = exp.alias_(ref_table, ref_alias, table=True)
        col_exprs = [_col_expr(name, table_alias) for name in cols]
        fk_any_null: exp.Expression = exp.Is(this=col_exprs[0], expression=exp.Null())
        for ce in col_exprs[1:]:
            fk_any_null = exp.Or(
                this=fk_any_null, expression=exp.Is(this=ce, expression=exp.Null())
            )

        join_conds: list[exp.Expression] = [
            exp.EQ(
                this=_col_expr(src_c, table_alias),
                expression=_col_expr(ref_c, ref_alias),
            )
            for src_c, ref_c in zip(cols, ref_cols, strict=True)
        ]
        where_expr: exp.Expression = join_conds[0]
        for jc in join_conds[1:]:
            where_expr = exp.And(this=where_expr, expression=jc)
        subq = exp.select(exp.Literal.number(1)).from_(ref_table_aliased).where(where_expr)
        return exp.Or(this=fk_any_null, expression=exp.Exists(this=subq))

    if op == PredicateOp.COLUMN_ORDER:
        col_name = _require_col(col_name)
        other_name = str(args["other"])
        c1 = _col_expr(col_name, table_alias)
        c2 = _col_expr(other_name, table_alias)
        cmp_op = args.get("op", "<=")
        cmp_expr = (
            exp.LT(this=c1, expression=c2) if cmp_op == "<" else exp.LTE(this=c1, expression=c2)
        )
        return exp.Or(
            this=exp.Or(
                this=exp.Is(this=c1, expression=exp.Null()),
                expression=exp.Is(this=c2, expression=exp.Null()),
            ),
            expression=cmp_expr,
        )

    if op == PredicateOp.NOT_FUTURE:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        grace_s = float(args.get("grace_seconds", 0))
        cutoff = (now.astimezone(UTC) + timedelta(seconds=grace_s)).replace(tzinfo=None)
        cutoff_lit = _cast_timestamp(exp.Literal.string(cutoff.isoformat(sep=" ")))
        return _null_passes(c, exp.LTE(this=_cast_timestamp(c), expression=cutoff_lit))

    if op == PredicateOp.WITHIN_AGE:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        max_days = float(args["max_days"])
        cutoff = (now.astimezone(UTC) - timedelta(days=max_days)).replace(tzinfo=None)
        cutoff_lit = _cast_timestamp(exp.Literal.string(cutoff.isoformat(sep=" ")))
        return _null_passes(c, exp.GTE(this=_cast_timestamp(c), expression=cutoff_lit))

    if op == PredicateOp.CASE_CONSISTENT:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        mode = str(args.get("mode", "dominant"))
        text_c = _cast_text(c)
        if mode == "lower":
            case_cond: exp.Expression = exp.EQ(this=text_c, expression=exp.Lower(this=text_c))
        elif mode == "upper":
            case_cond = exp.EQ(this=text_c, expression=exp.Upper(this=text_c))
        elif mode == "title":
            case_cond = exp.RegexpLike(
                this=text_c,
                expression=exp.Literal.string(r"^[A-Z][a-z]*(\s+[A-Z][a-z]*)*$"),
            )
        else:
            # Dominant mode: compare lower vs upper counts over the table window.
            lower_cnt = exp.Window(
                this=exp.Count(
                    this=exp.If(
                        this=exp.EQ(this=text_c, expression=exp.Lower(this=text_c)),
                        true=exp.Literal.number(1),
                    )
                )
            )
            upper_cnt = exp.Window(
                this=exp.Count(
                    this=exp.If(
                        this=exp.EQ(this=text_c, expression=exp.Upper(this=text_c)),
                        true=exp.Literal.number(1),
                    )
                )
            )
            case_cond = exp.If(
                this=exp.GTE(this=lower_cnt, expression=upper_cnt),
                true=exp.EQ(this=text_c, expression=exp.Lower(this=text_c)),
                false=exp.EQ(this=text_c, expression=exp.Upper(this=text_c)),
            )
        return _null_passes(c, _not_remediated_or_pass(c, case_cond))

    if op == PredicateOp.NOT_OUTLIER_IQR:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        k = float(args.get("k", 1.5))
        min_samples = int(args.get("min_samples", 20))
        num_c = _cast_double(c)
        src_ref = exp.table_("__dq_src")
        cnt_win = exp.Window(this=exp.Count(this=num_c))
        q1_subq = exp.Subquery(
            this=exp.select(
                exp.WithinGroup(
                    this=exp.Anonymous(
                        this="PERCENTILE_CONT", expressions=[exp.Literal.number(0.25)]
                    ),
                    expression=exp.Order(expressions=[exp.Ordered(this=num_c)]),
                )
            ).from_(src_ref)
        )
        q3_subq = exp.Subquery(
            this=exp.select(
                exp.WithinGroup(
                    this=exp.Anonymous(
                        this="PERCENTILE_CONT", expressions=[exp.Literal.number(0.75)]
                    ),
                    expression=exp.Order(expressions=[exp.Ordered(this=num_c)]),
                )
            ).from_(src_ref)
        )
        iqr_expr = _paren(exp.Sub(this=q3_subq, expression=q1_subq))
        lo_bound = _paren(
            exp.Sub(
                this=q1_subq, expression=exp.Mul(this=exp.Literal.number(k), expression=iqr_expr)
            )
        )
        hi_bound = _paren(
            exp.Add(
                this=q3_subq, expression=exp.Mul(this=exp.Literal.number(k), expression=iqr_expr)
            )
        )
        in_bounds = _paren(
            exp.And(
                this=exp.GTE(this=num_c, expression=lo_bound),
                expression=exp.LTE(this=num_c, expression=hi_bound),
            )
        )
        skip_cond = _paren(
            exp.Or(
                this=exp.LT(this=cnt_win, expression=exp.Literal.number(min_samples)),
                expression=exp.EQ(this=iqr_expr, expression=exp.Literal.number(0)),
            )
        )
        return _null_passes(c, _paren(exp.Or(this=skip_cond, expression=in_bounds)))

    if op == PredicateOp.NOT_OUTLIER_ZSCORE:
        col_name = _require_col(col_name)
        c = _col_expr(col_name, table_alias)
        threshold = float(args.get("threshold", 3.0))
        min_samples = int(args.get("min_samples", 20))
        num_c = _cast_double(c)
        cnt_win = exp.Window(this=exp.Count(this=num_c))
        avg_win = exp.Window(this=exp.Avg(this=num_c))
        std_win = exp.Window(this=exp.StddevSamp(this=num_c))
        z_expr = exp.Div(
            this=exp.Abs(this=exp.Sub(this=num_c, expression=avg_win)),
            expression=std_win,
        )
        z_skip_cond = _paren(
            exp.Or(
                this=exp.LT(this=cnt_win, expression=exp.Literal.number(min_samples)),
                expression=exp.Or(
                    this=exp.Is(this=std_win, expression=exp.Null()),
                    expression=exp.EQ(this=std_win, expression=exp.Literal.number(0)),
                ),
            )
        )
        return _null_passes(
            c,
            _paren(
                exp.Or(
                    this=z_skip_cond,
                    expression=exp.LTE(this=z_expr, expression=exp.Literal.number(threshold)),
                )
            ),
        )

    raise ValueError(f"Unsupported PredicateOp: {op}")


def compile_valid_expr(
    predicate: Predicate,
    *,
    now: datetime,
    table_alias: str | None = None,
    available_columns: list[str] | None = None,
    accepted_values: set[str] | None = None,
    primary_column: str | None = None,
) -> exp.Expression:
    """Compile a ``Predicate`` into a boolean ``sqlglot`` expression (TRUE = valid row)."""
    res: exp.Expression
    if predicate.op == PredicateOp.AND:
        exprs = [
            compile_valid_expr(
                c, now=now, table_alias=table_alias, available_columns=available_columns
            )
            for c in predicate.children
        ]
        res = exprs[0]
        for e in exprs[1:]:
            res = exp.And(this=res, expression=e)
    elif predicate.op == PredicateOp.OR:
        exprs = [
            compile_valid_expr(
                c, now=now, table_alias=table_alias, available_columns=available_columns
            )
            for c in predicate.children
        ]
        res = exprs[0]
        for e in exprs[1:]:
            res = exp.Or(this=res, expression=e)
    elif predicate.op == PredicateOp.NOT:
        child_expr = compile_valid_expr(
            predicate.children[0],
            now=now,
            table_alias=table_alias,
            available_columns=available_columns,
        )
        res = exp.Not(this=child_expr)
    else:
        res = _compile_leaf(
            predicate,
            now=now,
            table_alias=table_alias,
            available_columns=available_columns,
        )

    # Exclude accepted_values (dispositions marked as valid)
    col_for_accepted = primary_column or predicate.column
    if accepted_values and col_for_accepted:
        c = _col_expr(col_for_accepted, table_alias)
        in_accepted = exp.In(
            this=_cast_text(c),
            expressions=[exp.Literal.string(v) for v in sorted(accepted_values)],
        )
        res = _paren(
            exp.Or(
                this=_paren(
                    exp.And(
                        this=exp.Not(this=exp.Is(this=c, expression=exp.Null())),
                        expression=in_accepted,
                    )
                ),
                expression=res,
            )
        )
    return res


def compile_reason_expr(  # noqa: PLR0911, PLR0912
    predicate: Predicate,
    *,
    table_alias: str | None = None,
) -> exp.Expression:
    """Compile a human-readable flag reason SQL expression for failing rows."""
    op = predicate.op
    col_name = predicate.column
    if op == PredicateOp.NOT_NULL and col_name:
        return exp.Literal.string("Null value")
    if op == PredicateOp.NOT_BLANK and col_name:
        c = _col_expr(col_name, table_alias)
        return exp.If(
            this=exp.Is(this=c, expression=exp.Null()),
            true=exp.Literal.string("Null value"),
            false=exp.Literal.string("Blank or whitespace value"),
        )
    if op == PredicateOp.NOT_PLACEHOLDER and col_name:
        c = _col_expr(col_name, table_alias)
        return exp.If(
            this=exp.Is(this=c, expression=exp.Null()),
            true=exp.Literal.string("Null value"),
            false=exp.Literal.string("Placeholder value"),
        )
    if op == PredicateOp.MATCHES_REGEX and col_name:
        custom_reason = predicate.args.get("reason")
        if isinstance(custom_reason, str) and custom_reason:
            return exp.Literal.string(custom_reason)
        return exp.Literal.string("Does not match expected pattern")
    if op == PredicateOp.IN_SET:
        return exp.Literal.string("Value not in allowed set")
    if op == PredicateOp.BETWEEN:
        return exp.Literal.string("Value out of allowed range")
    if op == PredicateOp.LENGTH_BETWEEN:
        return exp.Literal.string("Length out of allowed range")
    if op == PredicateOp.UNIQUE:
        return exp.Literal.string("Duplicate key value")
    if op == PredicateOp.NO_DUPLICATE_ROWS:
        return exp.Literal.string("Duplicate row")
    if op == PredicateOp.FK_EXISTS:
        return exp.Literal.string("Orphan foreign key")
    if op == PredicateOp.COLUMN_ORDER:
        return exp.Literal.string(f"Violates order with {predicate.args.get('other', '')}")
    if op == PredicateOp.NOT_FUTURE:
        return exp.Literal.string("Future timestamp")
    if op == PredicateOp.WITHIN_AGE:
        return exp.Literal.string("Record older than allowed age")
    if op == PredicateOp.CASE_CONSISTENT:
        return exp.Literal.string("Inconsistent text casing")
    if op in (PredicateOp.NOT_OUTLIER_IQR, PredicateOp.NOT_OUTLIER_ZSCORE):
        return exp.Literal.string("Statistical outlier")
    return exp.Literal.string(f"Failed {op.value} check")


def _src_cte_select(
    relation: str | exp.Select,
    needed_cols: list[str],
) -> exp.Select:
    if isinstance(relation, exp.Select):
        return relation
    cols = [_col_expr(c) for c in needed_cols] if needed_cols else [exp.Star()]
    return exp.select(*cols).from_(parse_table_expr(relation))


def build_evaluation_sql(
    relation: str | exp.Select,
    predicate: Predicate,
    *,
    row_key: list[str],
    now: datetime,
    key_sample: int = 20,
    available_columns: list[str] | None = None,
    accepted_values: set[str] | None = None,
    primary_column: str | None = None,
) -> tuple[str, str]:
    """Build ``(counts_sql, sample_keys_sql)`` in Postgres dialect.

    Uses CTEs ``__dq_src`` and ``__dq_eval`` computing ``__dq_valid`` per row so
    window functions and scalar percentile subqueries work in a single scan.
    """
    src_cols = list(dict.fromkeys([*row_key, *(available_columns or [])]))
    src_cte_select = _src_cte_select(relation, src_cols)
    valid_expr = compile_valid_expr(
        predicate,
        now=now,
        available_columns=available_columns,
        accepted_values=accepted_values,
        primary_column=primary_column,
    )
    select_cols: list[exp.Expr] = [_col_expr(k) for k in row_key]
    select_cols.append(exp.alias_(valid_expr, "__dq_valid"))
    cte_select = exp.select(*select_cols).from_(exp.table_("__dq_src"))

    count_query = (
        exp.select(
            exp.alias_(exp.Count(this=exp.Star()), "checked_rows"),
            exp.alias_(
                exp.Coalesce(
                    this=exp.Sum(
                        this=exp.If(
                            this=exp.Not(this=exp.column("__dq_valid")),
                            true=exp.Literal.number(1),
                            false=exp.Literal.number(0),
                        )
                    ),
                    expressions=[exp.Literal.number(0)],
                ),
                "violations",
            ),
        )
        .from_(exp.table_("__dq_eval"))
        .with_("__dq_src", as_=src_cte_select)
        .with_("__dq_eval", as_=cte_select)
    )

    sample_cols: list[exp.Expr] = [_col_expr(k) for k in row_key]
    if not sample_cols:
        sample_cols = [exp.alias_(exp.Literal.number(1), "__dq_dummy")]
    order_exprs = [exp.Ordered(this=_col_expr(k)) for k in row_key]
    sample_query = (
        exp.select(*sample_cols)
        .from_(exp.table_("__dq_eval"))
        .where(exp.Not(this=exp.column("__dq_valid")))
        .with_("__dq_src", as_=src_cte_select)
        .with_("__dq_eval", as_=cte_select)
    )
    if order_exprs:
        sample_query = sample_query.order_by(*order_exprs)
    sample_query = sample_query.limit(max(0, key_sample))

    return count_query.sql(dialect="postgres"), sample_query.sql(dialect="postgres")


def build_affected_rows_sql(
    relation: str | exp.Select,
    predicate: Predicate,
    *,
    row_key: list[str],
    select_columns: list[str],
    now: datetime,
    offset: int = 0,
    limit: int = 50,
    keyset_after: dict[str, Any] | None = None,
    search: str | None = None,
    flag_reason: str | None = None,
    available_columns: list[str] | None = None,
    accepted_values: set[str] | None = None,
    primary_column: str | None = None,
) -> tuple[str, str]:
    """Build ``(total_sql, rows_sql)`` for paged affected rows (supports keyset paging)."""
    all_cols = list(dict.fromkeys([*row_key, *select_columns]))
    src_cte_select = _src_cte_select(relation, all_cols)
    valid_expr = compile_valid_expr(
        predicate,
        now=now,
        available_columns=available_columns,
        accepted_values=accepted_values,
        primary_column=primary_column,
    )
    reason_expr = compile_reason_expr(predicate)

    cte_cols: list[exp.Expr] = [_col_expr(c) for c in all_cols]
    cte_cols.append(exp.alias_(valid_expr, "__dq_valid"))
    cte_cols.append(exp.alias_(reason_expr, "__dq_reason"))

    cte_select = exp.select(*cte_cols).from_(exp.table_("__dq_src"))

    where_parts: list[exp.Expression] = [exp.Not(this=exp.column("__dq_valid"))]
    if flag_reason:
        where_parts.append(
            exp.EQ(this=exp.column("__dq_reason"), expression=exp.Literal.string(flag_reason))
        )
    if search and all_cols:
        like_pat = exp.Literal.string(f"%{search.lower()}%")
        search_conds = [
            exp.Like(this=exp.Lower(this=_cast_text(_col_expr(c))), expression=like_pat)
            for c in all_cols
        ]
        or_expr: exp.Expression = search_conds[0]
        for sc in search_conds[1:]:
            or_expr = exp.Or(this=or_expr, expression=sc)
        where_parts.append(or_expr)

    base_where = where_parts[0]
    for wp in where_parts[1:]:
        base_where = exp.And(this=base_where, expression=wp)

    total_query = (
        exp.select(exp.alias_(exp.Count(this=exp.Star()), "total"))
        .from_(exp.table_("__dq_eval"))
        .where(base_where)
        .with_("__dq_src", as_=src_cte_select)
        .with_("__dq_eval", as_=cte_select)
    )

    rows_where = base_where
    if keyset_after and row_key:
        # Lexicographic tuple comparison for keyset pagination: (k1, k2) > (v1, v2)
        key_cols = [_col_expr(k) for k in row_key]
        key_vals = [_literal(keyset_after[k]) for k in row_key]
        if len(key_cols) == 1:
            keyset_cond: exp.Expression = exp.GT(this=key_cols[0], expression=key_vals[0])
        else:
            keyset_cond = exp.GT(
                this=exp.Tuple(expressions=key_cols),
                expression=exp.Tuple(expressions=key_vals),
            )
        rows_where = exp.And(this=rows_where, expression=keyset_cond)

    out_cols: list[exp.Expression] = [_col_expr(c) for c in all_cols]
    out_cols.append(exp.column("__dq_reason"))
    rows_query = (
        exp.select(*out_cols)
        .from_(exp.table_("__dq_eval"))
        .where(rows_where)
        .with_("__dq_src", as_=src_cte_select)
        .with_("__dq_eval", as_=cte_select)
    )
    if row_key:
        rows_query = rows_query.order_by(*[exp.Ordered(this=_col_expr(k)) for k in row_key])
    if not keyset_after and offset > 0:
        rows_query = rows_query.offset(offset)
    rows_query = rows_query.limit(limit)

    return total_query.sql(dialect="postgres"), rows_query.sql(dialect="postgres")


def validate_sqlglot_compile(sql: str) -> exp.Expr | None:
    """Parse SQL in postgres dialect to verify syntactic validity."""
    return sqlglot.parse_one(sql, read="postgres")
