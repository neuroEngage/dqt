"""Pure SQL validation and safe relation substitution for saved metrics."""

from __future__ import annotations

import sqlglot
from sqlglot import exp

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError

_FORBIDDEN_EXPRESSIONS: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Command,
    exp.Into,
    exp.Merge,
    exp.TruncateTable,
    exp.Grant,
    exp.Revoke,
)

_RELATION_PLACEHOLDER = "{{relation}}"
_SCHEMA_TABLE_PARTS = 2
_MAX_RELATION_PARTS = 3


def quote_relation(relation: str) -> str:
    """Quote a ``schema.table`` or ``table`` identifier safely via sqlglot.

    Raises AppError(VALIDATION_ERROR) when ``relation`` is empty or invalid.
    """
    stripped = relation.strip()
    if not stripped:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Relation name must not be empty")
    parts = [p.strip() for p in stripped.split(".")]
    if any(not p for p in parts) or len(parts) > _MAX_RELATION_PARTS:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            "Invalid relation identifier",
            {"relation": relation},
        )
    if len(parts) == 1:
        table_exp = exp.table_(parts[0], quoted=True)
    elif len(parts) == _SCHEMA_TABLE_PARTS:
        table_exp = exp.table_(parts[1], db=parts[0], quoted=True)
    else:
        table_exp = exp.table_(parts[2], db=parts[1], catalog=parts[0], quoted=True)
    return table_exp.sql(dialect="postgres")


def prepare_saved_metric_sql(sql: str, relation: str | None = None) -> str:
    """Validate saved-metric SQL as a single read-only SELECT and substitute ``{{relation}}``.

    Edge cases:
    - Empty or whitespace-only SQL -> SQL_NOT_ALLOWED.
    - Multiple statements (e.g. ``SELECT 1; DROP TABLE x``) -> SQL_NOT_ALLOWED.
    - DML/DDL anywhere in AST (e.g. ``WITH d AS (DELETE ...) SELECT ...``, ``SELECT ... INTO``)
      -> SQL_NOT_ALLOWED.
    - Semicolons inside string literals are allowed when there is still a single SELECT.
    """
    if not sql or not sql.strip():
        raise AppError(ErrorCode.SQL_NOT_ALLOWED, "Saved metric SQL must not be empty")

    rendered = sql
    if _RELATION_PLACEHOLDER in sql:
        if relation is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "Relation is required when SQL uses {{relation}}",
            )
        rendered = sql.replace(_RELATION_PLACEHOLDER, quote_relation(relation))

    try:
        statements = sqlglot.parse(rendered, read="postgres")
    except sqlglot.errors.ParseError as exc:
        raise AppError(
            ErrorCode.SQL_NOT_ALLOWED,
            f"Invalid SQL syntax: {exc}",
        ) from exc

    non_empty = [stmt for stmt in statements if stmt is not None]
    if len(non_empty) != 1:
        raise AppError(
            ErrorCode.SQL_NOT_ALLOWED,
            "Saved metric SQL must contain exactly one SELECT statement",
        )

    stmt = non_empty[0]
    if not isinstance(stmt, (exp.Select, exp.Union)):
        raise AppError(
            ErrorCode.SQL_NOT_ALLOWED,
            "Saved metric SQL must be a SELECT query",
        )

    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_EXPRESSIONS):
            raise AppError(
                ErrorCode.SQL_NOT_ALLOWED,
                f"Forbidden SQL operation: {type(node).__name__}",
            )

    return stmt.sql(dialect="postgres")
