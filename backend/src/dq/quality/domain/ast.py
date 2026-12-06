"""Rule AST validation and safe regex subset checks (T4.1).

Pure domain logic: no database, HTTP, or IO dependencies.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import ValidationError

from dq.contracts.enums import PredicateOp
from dq.contracts.models import Predicate
from dq.platform.errors import validation_error

MAX_DEPTH = 5
MAX_NODES = 30
MAX_REGEX_LEN = 500

DEFAULT_PLACEHOLDERS: tuple[str, ...] = (
    "n/a",
    "na",
    "none",
    "unknown",
    "-",
    "?",
    "null",
    "nil",
    "nan",
)

REMEDIATION_SAFE_LABEL = "Not available"

_COMPOSITE_OPS = frozenset({PredicateOp.AND, PredicateOp.OR, PredicateOp.NOT})

# Forbidden regex constructs for Rust-regex + POSIX/ARE portability and ReDoS safety.
_FORBIDDEN_REGEX_TOKENS: tuple[tuple[str, str], ...] = (
    ("(?=", "lookahead assertions are not supported in the portable regex subset"),
    ("(?!", "negative lookahead assertions are not supported in the portable regex subset"),
    ("(?<=", "lookbehind assertions are not supported in the portable regex subset"),
    ("(?<!", "negative lookbehind assertions are not supported in the portable regex subset"),
    ("(?P<", "named groups are not supported in the portable regex subset"),
    ("(?P=", "backreferences are not supported in the portable regex subset"),
    ("\\g<", "backreferences are not supported in the portable regex subset"),
    ("\\p{", "Unicode property escapes are not supported in POSIX/ARE"),
    ("\\P{", "Unicode property escapes are not supported in POSIX/ARE"),
)

_BACKREF_RE = re.compile(r"(?<!\\)\\[1-9]")
_INLINE_FLAG_RE = re.compile(r"\(\?[imsuxa-]+[:)]")
_POSSESSIVE_RE = re.compile(r"(?<!\\)[+*?}]\+")


def _has_nested_quantifier(pattern: str) -> bool:  # noqa: PLR0912
    """Detect nested quantifiers such as ``(a+)+``, ``(a*)*``, ``([a-z]+)*``, ``(a|b+)+``."""
    # Track for each open '(' whether its body contains a quantifier.
    stack: list[bool] = []
    in_char_class = False
    i = 0
    n = len(pattern)

    while i < n:
        ch = pattern[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if in_char_class:
            if ch == "]":
                in_char_class = False
            i += 1
            continue
        if ch == "[":
            in_char_class = True
            i += 1
            continue
        if ch == "(":
            stack.append(False)
            i += 1
            continue
        if ch == ")":
            group_had_quant = stack.pop() if stack else False
            # Check if the closing ')' is immediately followed by a quantifier.
            next_ch = pattern[i + 1] if i + 1 < n else ""
            is_quantified = next_ch in {"+", "*", "?", "{"}
            if group_had_quant and is_quantified:
                return True
            if (is_quantified or group_had_quant) and stack:
                stack[-1] = True
            i += 1
            continue
        if ch in {"+", "*", "?"}:
            if stack:
                stack[-1] = True
            # Also reject adjacent quantifiers like a++ or a** (except lazy *?/+?/??).
            if i + 1 < n and pattern[i + 1] in {"+", "*"}:
                return True
        elif ch == "{":
            close = pattern.find("}", i + 1)
            if close != -1 and re.fullmatch(r"\d+(,\d*)?", pattern[i + 1 : close]):
                if stack:
                    stack[-1] = True
                i = close + 1
                continue
        i += 1
    return False


def validate_regex_pattern(pattern: Any) -> str:
    """Validate that ``pattern`` is a safe, portable regex of length <= 500.

    Rejects lookarounds, backreferences, inline flags, possessive quantifiers,
    and nested quantifiers that can cause catastrophic backtracking.
    """
    if not isinstance(pattern, str) or not pattern:
        raise validation_error("Regex pattern must be a non-empty string")
    if len(pattern) > MAX_REGEX_LEN:
        raise validation_error(
            f"Regex pattern exceeds maximum length of {MAX_REGEX_LEN} characters",
            {"length": len(pattern), "max_length": MAX_REGEX_LEN},
        )
    for token, reason in _FORBIDDEN_REGEX_TOKENS:
        if token in pattern:
            raise validation_error(f"Unsafe or non-portable regex: {reason}")
    if _BACKREF_RE.search(pattern):
        raise validation_error("Unsafe or non-portable regex: backreferences are not supported")
    if _INLINE_FLAG_RE.search(pattern):
        raise validation_error(
            "Inline regex flags are not supported; use args['case_insensitive'] instead"
        )
    if _POSSESSIVE_RE.search(pattern):
        raise validation_error("Possessive quantifiers are not supported in the portable subset")
    if _has_nested_quantifier(pattern):
        raise validation_error(
            "Regex rejected: nested quantifiers may cause catastrophic backtracking"
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        raise validation_error(f"Invalid regex pattern: {exc}") from exc
    return pattern


def referenced_columns(predicate: Predicate) -> set[str]:
    """Return all column names referenced anywhere in ``predicate``."""
    cols: set[str] = set()
    if predicate.column:
        cols.add(predicate.column)
    other = predicate.args.get("other")
    if isinstance(other, str) and other:
        cols.add(other)
    multi = predicate.args.get("columns")
    if isinstance(multi, list):
        for col in multi:
            if isinstance(col, str) and col:
                cols.add(col)
    for child in predicate.children:
        cols.update(referenced_columns(child))
    return cols


def predicate_from_dict(data: dict[str, Any]) -> Predicate:
    """Parse structured JSON into a ``Predicate`` model, raising ``VALIDATION_ERROR`` on failure."""
    try:
        return Predicate.model_validate(data)
    except ValidationError as exc:
        raise validation_error(
            "Invalid predicate structure",
            {"errors": exc.errors(include_url=False)},
        ) from exc


def _require_column(predicate: Predicate, available_columns: frozenset[str] | None) -> str:
    if not predicate.column or not isinstance(predicate.column, str):
        raise validation_error(f"Operator {predicate.op.value} requires a non-empty 'column'")
    if available_columns is not None and predicate.column not in available_columns:
        raise validation_error(
            f"Unknown column '{predicate.column}'",
            {"column": predicate.column},
        )
    return predicate.column


def _check_column_name(col: str, available_columns: frozenset[str] | None) -> None:
    if not col or not isinstance(col, str):
        raise validation_error("Column name must be a non-empty string")
    if available_columns is not None and col not in available_columns:
        raise validation_error(f"Unknown column '{col}'", {"column": col})


def _validate_leaf_args(  # noqa: PLR0911, PLR0912, PLR0915
    predicate: Predicate,
    available_columns: frozenset[str] | None,
) -> None:
    op = predicate.op
    args = predicate.args

    if op in (PredicateOp.NOT_NULL, PredicateOp.NOT_BLANK):
        _require_column(predicate, available_columns)
        return

    if op == PredicateOp.NOT_PLACEHOLDER:
        _require_column(predicate, available_columns)
        placeholders = args.get("placeholders")
        if placeholders is not None and (
            not isinstance(placeholders, list) or not all(isinstance(p, str) for p in placeholders)
        ):
            raise validation_error("NOT_PLACEHOLDER args['placeholders'] must be a list of strings")
        return

    if op == PredicateOp.MATCHES_REGEX:
        _require_column(predicate, available_columns)
        validate_regex_pattern(args.get("pattern"))
        ci = args.get("case_insensitive")
        if ci is not None and not isinstance(ci, bool):
            raise validation_error("MATCHES_REGEX args['case_insensitive'] must be a boolean")
        return

    if op == PredicateOp.IN_SET:
        _require_column(predicate, available_columns)
        values = args.get("values")
        if not isinstance(values, list) or len(values) == 0:
            raise validation_error("IN_SET requires a non-empty list in args['values']")
        return

    if op == PredicateOp.BETWEEN:
        _require_column(predicate, available_columns)
        lo = args.get("min")
        hi = args.get("max")
        if lo is None and hi is None:
            raise validation_error("BETWEEN requires at least one of args['min'] or args['max']")
        if (
            isinstance(lo, (int, float))
            and not isinstance(lo, bool)
            and isinstance(hi, (int, float))
            and not isinstance(hi, bool)
            and lo > hi
        ):
            raise validation_error("BETWEEN args['min'] cannot exceed args['max']")
        return

    if op == PredicateOp.LENGTH_BETWEEN:
        _require_column(predicate, available_columns)
        lo = args.get("min")
        hi = args.get("max")
        if lo is None and hi is None:
            raise validation_error(
                "LENGTH_BETWEEN requires at least one of args['min'] or args['max']"
            )
        if lo is not None and (not isinstance(lo, int) or isinstance(lo, bool) or lo < 0):
            raise validation_error("LENGTH_BETWEEN args['min'] must be a non-negative integer")
        if hi is not None and (not isinstance(hi, int) or isinstance(hi, bool) or hi < 0):
            raise validation_error("LENGTH_BETWEEN args['max'] must be a non-negative integer")
        if lo is not None and hi is not None and lo > hi:
            raise validation_error("LENGTH_BETWEEN args['min'] cannot exceed args['max']")
        return

    if op == PredicateOp.UNIQUE:
        cols = args.get("columns")
        if cols is not None:
            if not isinstance(cols, list) or len(cols) == 0:
                raise validation_error("UNIQUE args['columns'] must be a non-empty list")
            for c in cols:
                _check_column_name(c, available_columns)
        else:
            _require_column(predicate, available_columns)
        return

    if op == PredicateOp.NO_DUPLICATE_ROWS:
        cols = args.get("columns")
        if cols is not None:
            if not isinstance(cols, list) or len(cols) == 0:
                raise validation_error("NO_DUPLICATE_ROWS args['columns'] must be a non-empty list")
            for c in cols:
                _check_column_name(c, available_columns)
        return

    if op == PredicateOp.FK_EXISTS:
        cols = args.get("columns")
        if cols is not None:
            if not isinstance(cols, list) or len(cols) == 0:
                raise validation_error("FK_EXISTS args['columns'] must be a non-empty list")
            for c in cols:
                _check_column_name(c, available_columns)
            col_count = len(cols)
        else:
            _require_column(predicate, available_columns)
            col_count = 1
        ref_table = args.get("ref_table")
        ref_cols = args.get("ref_columns")
        if not isinstance(ref_table, str) or not ref_table:
            raise validation_error("FK_EXISTS requires a non-empty args['ref_table']")
        if (
            not isinstance(ref_cols, list)
            or len(ref_cols) != col_count
            or not all(isinstance(c, str) and c for c in ref_cols)
        ):
            raise validation_error(
                "FK_EXISTS args['ref_columns'] must match the number of source columns"
            )
        return

    if op == PredicateOp.COLUMN_ORDER:
        _require_column(predicate, available_columns)
        other = args.get("other")
        if not isinstance(other, str) or not other:
            raise validation_error("COLUMN_ORDER requires args['other'] column name")
        _check_column_name(other, available_columns)
        cmp_op = args.get("op", "<=")
        if cmp_op not in ("<=", "<"):
            raise validation_error("COLUMN_ORDER args['op'] must be '<=' or '<'")
        return

    if op == PredicateOp.NOT_FUTURE:
        _require_column(predicate, available_columns)
        grace = args.get("grace_seconds", 0)
        if not isinstance(grace, (int, float)) or isinstance(grace, bool) or grace < 0:
            raise validation_error("NOT_FUTURE args['grace_seconds'] must be >= 0")
        return

    if op == PredicateOp.WITHIN_AGE:
        _require_column(predicate, available_columns)
        max_days = args.get("max_days")
        if not isinstance(max_days, (int, float)) or isinstance(max_days, bool) or max_days <= 0:
            raise validation_error("WITHIN_AGE requires args['max_days'] > 0")
        return

    if op == PredicateOp.CASE_CONSISTENT:
        _require_column(predicate, available_columns)
        mode = args.get("mode", "dominant")
        if mode not in ("lower", "upper", "title", "dominant"):
            raise validation_error(
                "CASE_CONSISTENT args['mode'] must be one of lower, upper, title, dominant"
            )
        return

    if op == PredicateOp.NOT_OUTLIER_IQR:
        _require_column(predicate, available_columns)
        k = args.get("k", 1.5)
        if not isinstance(k, (int, float)) or isinstance(k, bool) or k <= 0:
            raise validation_error("NOT_OUTLIER_IQR args['k'] must be > 0")
        return

    if op == PredicateOp.NOT_OUTLIER_ZSCORE:
        _require_column(predicate, available_columns)
        threshold = args.get("threshold", 3.0)
        if not isinstance(threshold, (int, float)) or isinstance(threshold, bool) or threshold <= 0:
            raise validation_error("NOT_OUTLIER_ZSCORE args['threshold'] must be > 0")
        return


def validate_predicate(
    predicate: Predicate,
    *,
    available_columns: set[str] | frozenset[str] | list[str] | None = None,
) -> None:
    """Validate a ``Predicate`` AST against depth, node count, column, and arg constraints.

    Raises ``AppError(ErrorCode.VALIDATION_ERROR)`` on any violation.
    """
    col_set = frozenset(available_columns) if available_columns is not None else None
    node_count = 0

    def _walk(node: Predicate, depth: int) -> None:
        nonlocal node_count
        if depth > MAX_DEPTH:
            raise validation_error(
                f"Predicate exceeds maximum nesting depth of {MAX_DEPTH}",
                {"max_depth": MAX_DEPTH, "depth": depth},
            )
        node_count += 1
        if node_count > MAX_NODES:
            raise validation_error(
                f"Predicate exceeds maximum node count of {MAX_NODES}",
                {"max_nodes": MAX_NODES},
            )

        if node.op in _COMPOSITE_OPS:
            if node.column is not None:
                raise validation_error(
                    f"Composite operator {node.op.value} must not specify 'column'"
                )
            if node.op == PredicateOp.NOT:
                if len(node.children) != 1:
                    raise validation_error("NOT operator requires exactly 1 child predicate")
            elif len(node.children) < 1:
                raise validation_error(
                    f"{node.op.value.upper()} operator requires at least 1 child predicate"
                )
            for child in node.children:
                _walk(child, depth + 1)
            return

        if node.children:
            raise validation_error(f"Leaf operator {node.op.value} must not have child predicates")
        _validate_leaf_args(node, col_set)

    _walk(predicate, depth=1)
