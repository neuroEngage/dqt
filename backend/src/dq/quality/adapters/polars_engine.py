"""Polars-based PredicateEngine implementation (T4.2).

Implements every PredicateOp with the two-valued NULL contract from
ARCHITECTURE.md section 5, counts violations, returns a capped sample of
failing keys, and provides a human-readable ``reason_expr`` for Investigate.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl

from dq.contracts.enums import CheckStatus, PredicateOp
from dq.contracts.models import AffectedRow, DatasetRef, Page, Predicate, RuleResult, RuleSpec
from dq.contracts.ports import Clock, DatasetReader
from dq.platform.clock import SystemClock
from dq.quality.domain.ast import DEFAULT_PLACEHOLDERS, REMEDIATION_SAFE_LABEL, referenced_columns

_ZERO_WIDTH_PATTERN = "[\u200b\u200c\u200d\ufeff]"
_ROW_NUM_COL = "__dq_row_num"
_VALID_COL = "__dq_valid"
_REASON_COL = "__dq_reason"


def compute_status(violations: int, checked_rows: int, rule: RuleSpec) -> tuple[CheckStatus, float]:
    """Compute ``(CheckStatus, violation_pct)`` from counts and rule thresholds."""
    if checked_rows <= 0:
        return CheckStatus.PASSED, 0.0
    pct = 100.0 * violations / checked_rows
    if violations > 0 and pct >= rule.fail_pct:
        return CheckStatus.FAILED, pct
    if violations > 0 and pct >= rule.warn_pct:
        return CheckStatus.WARNING, pct
    return CheckStatus.PASSED, pct


def _strip_blank_expr(col_expr: pl.Expr) -> pl.Expr:
    return col_expr.cast(pl.String).str.replace_all(_ZERO_WIDTH_PATTERN, "").str.strip_chars()


def _null_passes(col_expr: pl.Expr, inner: pl.Expr) -> pl.Expr:
    return col_expr.is_null() | inner.fill_null(False)


def _require_col(col_name: str | None) -> str:
    if col_name is None:
        raise ValueError("Predicate requires a column name")
    return col_name


def _require_expr(expr: pl.Expr | None) -> pl.Expr:
    if expr is None:
        raise ValueError("Expected non-empty Polars expression")
    return expr


def _not_remediated_or(col_expr: pl.Expr, inner: pl.Expr) -> pl.Expr:
    return (col_expr.cast(pl.String) == pl.lit(REMEDIATION_SAFE_LABEL)) | inner


def _compile_text_and_set_leaf(pred: Predicate) -> pl.Expr:  # noqa: PLR0912
    op = pred.op
    args = pred.args
    col_name = pred.column
    col_name = _require_col(col_name)
    c = pl.col(col_name)

    if op == PredicateOp.NOT_NULL:
        return c.is_not_null()
    if op == PredicateOp.NOT_BLANK:
        return c.is_not_null() & (_strip_blank_expr(c).str.len_chars() > 0)
    if op == PredicateOp.NOT_PLACEHOLDER:
        placeholders = args.get("placeholders") or list(DEFAULT_PLACEHOLDERS)
        case_sensitive = bool(args.get("case_sensitive", False))
        trimmed = _strip_blank_expr(c)
        target = trimmed if case_sensitive else trimmed.str.to_lowercase()
        ph_set = [p if case_sensitive else p.lower() for p in placeholders]
        return c.is_not_null() & _not_remediated_or(c, ~target.is_in(ph_set))
    if op == PredicateOp.MATCHES_REGEX:
        pattern = str(args["pattern"])
        ci = bool(args.get("case_insensitive", False))
        effective_pattern = f"(?i){pattern}" if ci else pattern
        matched = c.cast(pl.String).str.contains(effective_pattern, literal=False)
        return _null_passes(c, _not_remediated_or(c, matched))
    if op == PredicateOp.IN_SET:
        values = list(args["values"])
        ci = bool(args.get("case_insensitive", False))
        if ci:
            in_expr = c.cast(pl.String).str.to_lowercase().is_in([str(v).lower() for v in values])
        elif all(isinstance(v, str) for v in values):
            in_expr = c.cast(pl.String).is_in([str(v) for v in values])
        else:
            in_expr = c.is_in(values)
        return _null_passes(c, _not_remediated_or(c, in_expr))
    if op == PredicateOp.CASE_CONSISTENT:
        mode = str(args.get("mode", "dominant"))
        text_c = c.cast(pl.String)
        if mode == "lower":
            cond = text_c == text_c.str.to_lowercase()
        elif mode == "upper":
            cond = text_c == text_c.str.to_uppercase()
        elif mode == "title":
            cond = text_c == text_c.str.to_titlecase()
        else:
            lower_cnt = (text_c == text_c.str.to_lowercase()).sum()
            upper_cnt = (text_c == text_c.str.to_uppercase()).sum()
            cond = (
                pl.when(lower_cnt >= upper_cnt)
                .then(text_c == text_c.str.to_lowercase())
                .otherwise(text_c == text_c.str.to_uppercase())
            )
        return _null_passes(c, _not_remediated_or(c, cond))
    raise ValueError(f"Unsupported text/set op: {op}")


def _compile_range_and_time_leaf(
    pred: Predicate,
    *,
    df_schema: dict[str, pl.DataType],
    now: datetime,
) -> pl.Expr:
    op = pred.op
    args = pred.args
    col_name = pred.column
    col_name = _require_col(col_name)
    c = pl.col(col_name)

    if op == PredicateOp.BETWEEN:
        lo, hi = args.get("min"), args.get("max")
        if isinstance(lo, str) or isinstance(hi, str):
            target = c.cast(pl.String).str.to_datetime(strict=False)
            cond: pl.Expr | None = None
            if lo is not None:
                cond = target >= pl.lit(lo).str.to_datetime(strict=False)
            if hi is not None:
                c_hi = target <= pl.lit(hi).str.to_datetime(strict=False)
                cond = c_hi if cond is None else (cond & c_hi)
            return _null_passes(c, _require_expr(cond))
        num_c = c.cast(pl.Float64, strict=False)
        cond = None
        if lo is not None:
            cond = num_c >= float(lo)
        if hi is not None:
            c_hi = num_c <= float(hi)
            cond = c_hi if cond is None else (cond & c_hi)
        return _null_passes(c, _require_expr(cond))

    if op == PredicateOp.LENGTH_BETWEEN:
        lo, hi = args.get("min"), args.get("max")
        length_expr = c.cast(pl.String).str.len_chars()
        cond = None
        if lo is not None:
            cond = length_expr >= int(lo)
        if hi is not None:
            c_hi = length_expr <= int(hi)
            cond = c_hi if cond is None else (cond & c_hi)
        return _null_passes(c, _not_remediated_or(c, _require_expr(cond)))

    if op == PredicateOp.COLUMN_ORDER:
        other = str(args["other"])
        c2 = pl.col(other)
        cmp_expr = (c < c2) if args.get("op", "<=") == "<" else (c <= c2)
        return c.is_null() | c2.is_null() | cmp_expr

    if op == PredicateOp.NOT_FUTURE:
        grace_s = float(args.get("grace_seconds", 0))
        cutoff = (now.astimezone(UTC) + timedelta(seconds=grace_s)).replace(tzinfo=None)
        return _null_passes(
            c, _to_naive_datetime_expr(c, df_schema.get(col_name)) <= pl.lit(cutoff)
        )

    if op == PredicateOp.WITHIN_AGE:
        max_days = float(args["max_days"])
        cutoff = (now.astimezone(UTC) - timedelta(days=max_days)).replace(tzinfo=None)
        return _null_passes(
            c, _to_naive_datetime_expr(c, df_schema.get(col_name)) >= pl.lit(cutoff)
        )

    raise ValueError(f"Unsupported range/time op: {op}")


def _compile_relational_and_stat_leaf(
    pred: Predicate,
    *,
    df_columns: list[str],
    reference_frames: dict[str, pl.DataFrame] | None,
) -> pl.Expr:
    op = pred.op
    args = pred.args
    col_name = pred.column

    if op == PredicateOp.UNIQUE:
        cols: list[str] = list(args["columns"]) if args.get("columns") else [col_name or ""]
        ci = bool(args.get("case_insensitive", False))
        any_null = pl.col(cols[0]).is_null()
        for cname in cols[1:]:
            any_null = any_null | pl.col(cname).is_null()
        part_exprs = [
            pl.col(cname).cast(pl.String).str.to_lowercase() if ci else pl.col(cname)
            for cname in cols
        ]
        return any_null | (pl.len().over(part_exprs) <= 1)

    if op == PredicateOp.NO_DUPLICATE_ROWS:
        cols = list(args.get("columns") or df_columns)
        if not cols and col_name:
            cols = [col_name]
        ci = bool(args.get("case_insensitive", False))
        part_exprs = [
            pl.col(cname).cast(pl.String).str.to_lowercase() if ci else pl.col(cname)
            for cname in cols
        ]
        return pl.len().over(part_exprs) <= 1

    if op == PredicateOp.FK_EXISTS:
        cols = list(args["columns"]) if args.get("columns") else [col_name or ""]
        ref_table = str(args["ref_table"])
        ref_cols = list(args["ref_columns"])
        any_null = pl.col(cols[0]).is_null()
        for cname in cols[1:]:
            any_null = any_null | pl.col(cname).is_null()
        ref_df = (reference_frames or {}).get(ref_table)
        if ref_df is None:
            raise ValueError(f"Reference table '{ref_table}' not available for FK_EXISTS")
        for rc in ref_cols:
            if rc not in ref_df.columns:
                raise ValueError(f"Reference column '{rc}' not found in '{ref_table}'")
        if len(cols) == 1:
            valid_keys = ref_df[ref_cols[0]].drop_nulls().unique().to_list()
            return any_null | pl.col(cols[0]).is_in(valid_keys)
        sep = "\x1f"
        valid_tuples = set(ref_df.select(ref_cols).drop_nulls().iter_rows())
        valid_strs = [sep.join(str(v) for v in row) for row in valid_tuples]
        src_tuple_expr = pl.concat_str([pl.col(c).cast(pl.String) for c in cols], separator=sep)
        return any_null | src_tuple_expr.is_in(valid_strs)

    col_name = _require_col(col_name)
    c = pl.col(col_name)
    num_c = c.cast(pl.Float64, strict=False)
    cnt = num_c.count()
    min_samples = int(args.get("min_samples", 20))

    if op == PredicateOp.NOT_OUTLIER_IQR:
        k = float(args.get("k", 1.5))
        q1 = num_c.quantile(0.25, interpolation="linear")
        q3 = num_c.quantile(0.75, interpolation="linear")
        iqr = q3 - q1
        skip = (cnt < min_samples) | (iqr == 0) | iqr.is_null()
        return _null_passes(c, skip | ((num_c >= q1 - k * iqr) & (num_c <= q3 + k * iqr)))

    if op == PredicateOp.NOT_OUTLIER_ZSCORE:
        threshold = float(args.get("threshold", 3.0))
        mean = num_c.mean()
        std = num_c.std(ddof=1)
        skip = (cnt < min_samples) | std.is_null() | (std == 0)
        return _null_passes(c, skip | ((num_c - mean).abs() / std <= threshold))

    raise ValueError(f"Unsupported relational/stat op: {op}")


_TEXT_SET_OPS = frozenset(
    {
        PredicateOp.NOT_NULL,
        PredicateOp.NOT_BLANK,
        PredicateOp.NOT_PLACEHOLDER,
        PredicateOp.MATCHES_REGEX,
        PredicateOp.IN_SET,
        PredicateOp.CASE_CONSISTENT,
    }
)
_RANGE_TIME_OPS = frozenset(
    {
        PredicateOp.BETWEEN,
        PredicateOp.LENGTH_BETWEEN,
        PredicateOp.COLUMN_ORDER,
        PredicateOp.NOT_FUTURE,
        PredicateOp.WITHIN_AGE,
    }
)


def _compile_polars_leaf(
    pred: Predicate,
    *,
    df_columns: list[str],
    df_schema: dict[str, pl.DataType],
    now: datetime,
    reference_frames: dict[str, pl.DataFrame] | None = None,
) -> pl.Expr:
    if pred.op in _TEXT_SET_OPS:
        return _compile_text_and_set_leaf(pred)
    if pred.op in _RANGE_TIME_OPS:
        return _compile_range_and_time_leaf(pred, df_schema=df_schema, now=now)
    return _compile_relational_and_stat_leaf(
        pred, df_columns=df_columns, reference_frames=reference_frames
    )


def _to_naive_datetime_expr(col_expr: pl.Expr, dtype: pl.DataType | None) -> pl.Expr:
    if isinstance(dtype, pl.Datetime):
        if dtype.time_zone is not None:
            return col_expr.dt.convert_time_zone("UTC").dt.replace_time_zone(None)
        return col_expr
    if isinstance(dtype, pl.Date):
        return col_expr.cast(pl.Datetime("us"))
    return col_expr.cast(pl.String).str.to_datetime(strict=False, time_zone=None)


def compile_polars_valid_expr(
    predicate: Predicate,
    *,
    df_columns: list[str],
    df_schema: dict[str, pl.DataType],
    now: datetime,
    reference_frames: dict[str, pl.DataFrame] | None = None,
    accepted_values: set[str] | None = None,
    primary_column: str | None = None,
) -> pl.Expr:
    """Compile a ``Predicate`` into a Polars boolean expression (True = valid row)."""
    if predicate.op == PredicateOp.AND:
        expr = compile_polars_valid_expr(
            predicate.children[0],
            df_columns=df_columns,
            df_schema=df_schema,
            now=now,
            reference_frames=reference_frames,
        )
        for child in predicate.children[1:]:
            expr = expr & compile_polars_valid_expr(
                child,
                df_columns=df_columns,
                df_schema=df_schema,
                now=now,
                reference_frames=reference_frames,
            )
    elif predicate.op == PredicateOp.OR:
        expr = compile_polars_valid_expr(
            predicate.children[0],
            df_columns=df_columns,
            df_schema=df_schema,
            now=now,
            reference_frames=reference_frames,
        )
        for child in predicate.children[1:]:
            expr = expr | compile_polars_valid_expr(
                child,
                df_columns=df_columns,
                df_schema=df_schema,
                now=now,
                reference_frames=reference_frames,
            )
    elif predicate.op == PredicateOp.NOT:
        expr = ~compile_polars_valid_expr(
            predicate.children[0],
            df_columns=df_columns,
            df_schema=df_schema,
            now=now,
            reference_frames=reference_frames,
        )
    else:
        expr = _compile_polars_leaf(
            predicate,
            df_columns=df_columns,
            df_schema=df_schema,
            now=now,
            reference_frames=reference_frames,
        )

    col_for_accepted = primary_column or predicate.column
    if accepted_values and col_for_accepted:
        c = pl.col(col_for_accepted)
        expr = (c.is_not_null() & c.cast(pl.String).is_in(sorted(accepted_values))) | expr
    return expr


_STATIC_REASONS: dict[PredicateOp, str] = {
    PredicateOp.IN_SET: "Value not in allowed set",
    PredicateOp.BETWEEN: "Value out of allowed range",
    PredicateOp.LENGTH_BETWEEN: "Length out of allowed range",
    PredicateOp.UNIQUE: "Duplicate key value",
    PredicateOp.NO_DUPLICATE_ROWS: "Duplicate row",
    PredicateOp.FK_EXISTS: "Orphan foreign key",
    PredicateOp.NOT_FUTURE: "Future timestamp",
    PredicateOp.WITHIN_AGE: "Record older than allowed age",
    PredicateOp.CASE_CONSISTENT: "Inconsistent text casing",
    PredicateOp.NOT_OUTLIER_IQR: "Statistical outlier",
    PredicateOp.NOT_OUTLIER_ZSCORE: "Statistical outlier",
}


def compile_polars_reason_expr(predicate: Predicate) -> pl.Expr:  # noqa: PLR0911
    """Build a Polars ``reason_expr`` explaining *why* a row failed."""
    op = predicate.op
    col_name = predicate.column
    if op == PredicateOp.NOT_NULL and col_name:
        return pl.lit("Null value")
    if op in (PredicateOp.NOT_BLANK, PredicateOp.NOT_PLACEHOLDER) and col_name:
        non_null_msg = (
            "Blank or whitespace value" if op == PredicateOp.NOT_BLANK else "Placeholder value"
        )
        return (
            pl.when(pl.col(col_name).is_null())
            .then(pl.lit("Null value"))
            .otherwise(pl.lit(non_null_msg))
        )
    if op == PredicateOp.MATCHES_REGEX and col_name:
        text_c = pl.col(col_name).cast(pl.String)
        pattern = str(predicate.args.get("pattern", ""))
        custom_reason = predicate.args.get("reason")
        if "@" in pattern:
            return (
                pl.when(text_c.str.contains(r"\s"))
                .then(pl.lit("Spaces in email"))
                .when(~text_c.str.contains("@", literal=True))
                .then(pl.lit("Missing @"))
                .when(text_c.str.count_matches("@", literal=True) > 1)
                .then(pl.lit("Multiple @"))
                .when(~text_c.str.contains(r"@[^@]+\.[^@]+"))
                .then(pl.lit("Incomplete domain"))
                .otherwise(pl.lit("Invalid char"))
            )
        if isinstance(custom_reason, str) and custom_reason:
            return pl.lit(custom_reason)
        return pl.lit("Does not match expected pattern")
    if op == PredicateOp.COLUMN_ORDER:
        return pl.lit(f"Violates order with {predicate.args.get('other', '')}")
    if op in _STATIC_REASONS:
        return pl.lit(_STATIC_REASONS[op])
    return pl.lit(f"Failed {op.value} check")


class PolarsEngine:
    """``PredicateEngine`` backed by Polars LazyFrame/DataFrame evaluation."""

    def __init__(
        self,
        reader: DatasetReader,
        *,
        clock: Clock | None = None,
        reference_frames: dict[str, pl.DataFrame] | None = None,
    ) -> None:
        self._reader = reader
        self._clock = clock or SystemClock()
        self._reference_frames = reference_frames or {}
        self.last_warnings: list[str] = []

    def _check_cross_source_fk(self, ref: DatasetRef, rule: RuleSpec) -> str | None:
        def _find_fk(pred: Predicate) -> str | None:
            if pred.op == PredicateOp.FK_EXISTS:
                fk_src = pred.args.get("ref_source_id")
                if fk_src and fk_src != ref.source_id:
                    return f"Cross-source FK check skipped ({fk_src} != {ref.source_id})"
            for child in pred.children:
                msg = _find_fk(child)
                if msg:
                    return msg
            return None

        return _find_fk(rule.predicate)

    def evaluate(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        key_sample: int,
        accepted_values: set[str] | None = None,
    ) -> RuleResult:
        """Evaluate ``rule`` over ``ref`` using Polars."""
        self.last_warnings = []
        cross_msg = self._check_cross_source_fk(ref, rule)
        if cross_msg:
            return RuleResult(
                rule_id=rule.rule_id,
                status=CheckStatus.PASSED,
                checked_rows=0,
                violations=0,
                violation_pct=0.0,
                error=cross_msg,
            )

        try:
            lf = self._reader.scan(ref)
            schema = lf.collect_schema()
            df_columns = list(schema.names())
            missing = sorted(referenced_columns(rule.predicate) - set(df_columns))
            if missing:
                return RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.FAILED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                    error=f"Missing column(s): {', '.join(missing)}",
                )

            df = lf.collect()
            checked_rows = df.height
            if checked_rows == 0:
                return RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.PASSED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                )

            primary_col = rule.columns[0] if rule.columns else None
            valid_expr = compile_polars_valid_expr(
                rule.predicate,
                df_columns=df_columns,
                df_schema=dict(schema),
                now=self._clock.now(),
                reference_frames=self._reference_frames,
                accepted_values=accepted_values,
                primary_column=primary_col,
            )

            evaluated = df.with_row_index(_ROW_NUM_COL, offset=1).with_columns(
                valid_expr.alias(_VALID_COL)
            )
            failing = evaluated.filter(~pl.col(_VALID_COL))
            violations = failing.height
            status, pct = compute_status(violations, checked_rows, rule)

            key_cols = [k for k in ref.row_key if k in df_columns]
            if not key_cols:
                self.last_warnings.append("unstable keys: dataset has no row_key")
                sample_rows = failing.select(_ROW_NUM_COL).head(max(0, key_sample)).to_dicts()
                failing_keys = [{"__row_number": r[_ROW_NUM_COL]} for r in sample_rows]
            else:
                failing_keys = failing.select(key_cols).head(max(0, key_sample)).to_dicts()

            return RuleResult(
                rule_id=rule.rule_id,
                status=status,
                checked_rows=checked_rows,
                violations=violations,
                violation_pct=round(pct, 6),
                failing_keys_sample=failing_keys,
            )
        except Exception as exc:
            return RuleResult(
                rule_id=rule.rule_id,
                status=CheckStatus.FAILED,
                checked_rows=0,
                violations=0,
                violation_pct=0.0,
                error=str(exc),
            )

    def affected_rows(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        offset: int,
        limit: int,
        keyset_after: dict[str, Any] | None = None,
        search: str | None = None,
        flag_reason: str | None = None,
        accepted_values: set[str] | None = None,
    ) -> Page[AffectedRow]:
        """Return a page of failing rows with ``flag_reason`` labels."""
        lf = self._reader.scan(ref)
        schema = lf.collect_schema()
        df_columns = list(schema.names())
        df = lf.collect()
        if df.height == 0:
            return Page(items=[], total=0, offset=offset, limit=limit)

        primary_col = rule.columns[0] if rule.columns else None
        valid_expr = compile_polars_valid_expr(
            rule.predicate,
            df_columns=df_columns,
            df_schema=dict(schema),
            now=self._clock.now(),
            reference_frames=self._reference_frames,
            accepted_values=accepted_values,
            primary_column=primary_col,
        )
        reason_expr = compile_polars_reason_expr(rule.predicate)

        failing = (
            df.with_row_index(_ROW_NUM_COL, offset=1)
            .with_columns(valid_expr.alias(_VALID_COL), reason_expr.alias(_REASON_COL))
            .filter(~pl.col(_VALID_COL))
        )

        if flag_reason:
            failing = failing.filter(pl.col(_REASON_COL) == flag_reason)

        if search and df_columns:
            needle = search.lower()
            search_expr = (
                pl.col(df_columns[0])
                .cast(pl.String)
                .str.to_lowercase()
                .str.contains(needle, literal=True)
                .fill_null(False)
            )
            for cname in df_columns[1:]:
                search_expr = search_expr | (
                    pl.col(cname)
                    .cast(pl.String)
                    .str.to_lowercase()
                    .str.contains(needle, literal=True)
                    .fill_null(False)
                )
            failing = failing.filter(search_expr)

        key_cols = [k for k in ref.row_key if k in df_columns]
        sort_cols = key_cols if key_cols else [_ROW_NUM_COL]
        failing = failing.sort(sort_cols)
        total = failing.height

        if keyset_after and key_cols:
            # Lexicographic filter for keyset pagination
            ks_expr: pl.Expr | None = None
            for idx in range(len(key_cols)):
                k = key_cols[idx]
                gt_part = pl.col(k) > pl.lit(keyset_after[k])
                for prev_k in key_cols[:idx]:
                    gt_part = (pl.col(prev_k) == pl.lit(keyset_after[prev_k])) & gt_part
                ks_expr = gt_part if ks_expr is None else (ks_expr | gt_part)
            paged = failing.filter(_require_expr(ks_expr)).head(limit)
        else:
            paged = failing.slice(offset, limit)

        items: list[AffectedRow] = []
        for row in paged.to_dicts():
            key_dict = (
                {k: row[k] for k in key_cols} if key_cols else {"__row_number": row[_ROW_NUM_COL]}
            )
            values_dict = {c: row[c] for c in df_columns}
            items.append(
                AffectedRow(
                    key=key_dict,
                    values=values_dict,
                    flag_reason=str(row[_REASON_COL]),
                )
            )
        return Page(items=items, total=total, offset=offset, limit=limit)
