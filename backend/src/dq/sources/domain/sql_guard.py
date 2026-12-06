"""SQLGuard: AST-level validation and LIMIT enforcement for user-supplied SQL (Postgres)."""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError

DEFAULT_MAX_QUERY_LENGTH = 20_000
DEFAULT_MAX_LIMIT = 10_000

_FORBIDDEN_EXPRESSION_TYPES: tuple[type[exp.Expr], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.TruncateTable,
    exp.Merge,
    exp.Copy,
    exp.Command,
    exp.Lock,
    exp.Set,
    exp.Grant,
    exp.Revoke,
    exp.Execute,
    exp.Analyze,
    exp.Into,
    exp.Returning,
)

_DANGEROUS_EXACT_FUNCTIONS = frozenset(
    {
        "pg_sleep",
        "pg_sleep_for",
        "pg_sleep_until",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_write_file",
        "pg_ls_dir",
        "pg_stat_file",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_execute_server_program",
        "pg_advisory_lock",
        "pg_advisory_unlock",
        "pg_try_advisory_lock",
        "set_config",
        "query_to_xml",
        "query_to_xmlschema",
        "table_to_xml",
        "database_to_xml",
        "brin_summarize_new_values",
        "gin_clean_pending_list",
    }
)

_DANGEROUS_FUNCTION_PREFIXES = ("lo_", "dblink")


def _extract_func_name(node: exp.Expr) -> str | None:
    if isinstance(node, exp.Anonymous):
        this = node.this
        if isinstance(this, exp.Identifier):
            return this.name
        if isinstance(this, str):
            return this
    if isinstance(node, exp.Func):
        return node.sql_name()
    return None


def _is_dangerous_function(name: str) -> bool:
    norm = name.strip().strip('"').lower()
    if "." in norm:
        norm = norm.rsplit(".", 1)[-1].strip('"')
    if norm in _DANGEROUS_EXACT_FUNCTIONS:
        return True
    return any(norm.startswith(prefix) for prefix in _DANGEROUS_FUNCTION_PREFIXES)


def _clamp_limit(stmt: exp.Select | exp.SetOperation, max_limit: int) -> None:
    limit_node = stmt.args.get("limit")
    if limit_node is None:
        stmt.limit(max_limit, copy=False)
        return

    expr = limit_node.expression if isinstance(limit_node, exp.Limit) else None
    if isinstance(expr, exp.Literal) and expr.is_int:
        try:
            val = int(expr.this)
        except ValueError:
            val = max_limit + 1
        if val <= 0 or val > max_limit:
            stmt.limit(max_limit, copy=False)
    else:
        # Replace LIMIT ALL, LIMIT NULL, or subqueries with safe max_limit
        stmt.limit(max_limit, copy=False)


def _decode_and_check_text(sql: str | bytes, max_length: int) -> str:
    if isinstance(sql, bytes):
        try:
            text = sql.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise AppError(ErrorCode.SQL_NOT_ALLOWED, "Query must be valid UTF-8") from exc
    else:
        text = sql
        try:
            text.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise AppError(
                ErrorCode.SQL_NOT_ALLOWED, "Query contains invalid UTF-8 characters"
            ) from exc

    stripped = text.strip()
    if not stripped:
        raise AppError(ErrorCode.SQL_NOT_ALLOWED, "Query must not be empty")
    if len(text) > max_length:
        raise AppError(
            ErrorCode.SQL_NOT_ALLOWED,
            f"Query exceeds maximum length of {max_length} characters",
            {"max_length": max_length},
        )
    return stripped


@dataclass(frozen=True, slots=True)
class SQLGuard:
    """Validates user-supplied PostgreSQL queries and enforces a row limit."""

    max_length: int = DEFAULT_MAX_QUERY_LENGTH
    default_limit: int = DEFAULT_MAX_LIMIT

    def validate(self, sql: str | bytes, *, max_limit: int | None = None) -> str:
        """Validate ``sql`` is a single read-only ``SELECT`` and return sanitized SQL.

        Edge cases:
        - Rejects non-UTF8 bytes or surrogates, empty queries, and queries > ``max_length``.
        - Rejects multiple statements (including hidden behind ``--`` or ``/* */`` comments).
        - Allows semicolons inside string literals (e.g. ``SELECT 'a;b'``).
        - Rejects DML/DDL, data-modifying CTEs, ``SELECT ... INTO``, ``FOR UPDATE``, ``COPY``.
        - Rejects dangerous functions regardless of casing, quoting, or ``pg_catalog.`` prefix.
        - Inserts or clamps ``LIMIT`` to ``min(requested, effective_max_limit)``.
        """
        stripped = _decode_and_check_text(sql, self.max_length)

        try:
            parsed = sqlglot.parse(stripped, read="postgres")
        except ParseError as exc:
            raise AppError(
                ErrorCode.SQL_NOT_ALLOWED,
                "Query could not be parsed as valid PostgreSQL SQL",
                {"reason": str(exc)},
            ) from exc

        statements = [stmt for stmt in parsed if stmt is not None]
        if len(statements) != 1:
            raise AppError(
                ErrorCode.SQL_NOT_ALLOWED,
                "Exactly one SQL statement is allowed",
                {"statement_count": len(statements)},
            )

        stmt = statements[0]
        if not isinstance(stmt, (exp.Select, exp.SetOperation)):
            raise AppError(
                ErrorCode.SQL_NOT_ALLOWED,
                "Only SELECT queries are allowed",
                {"statement_type": type(stmt).__name__},
            )

        for node in stmt.walk():
            if isinstance(node, _FORBIDDEN_EXPRESSION_TYPES):
                raise AppError(
                    ErrorCode.SQL_NOT_ALLOWED,
                    f"Forbidden SQL construct: {type(node).__name__}",
                    {"construct": type(node).__name__},
                )
            if isinstance(node, exp.Select) and (
                node.args.get("into") is not None or node.args.get("locks")
            ):
                raise AppError(
                    ErrorCode.SQL_NOT_ALLOWED,
                    "SELECT INTO and row-locking clauses (FOR UPDATE/SHARE) are not allowed",
                )
            func_name = _extract_func_name(node)
            if func_name is not None and _is_dangerous_function(func_name):
                raise AppError(
                    ErrorCode.SQL_NOT_ALLOWED,
                    f"Function '{func_name}' is not allowed",
                    {"function": func_name},
                )

        effective_limit = (
            self.default_limit if max_limit is None else min(max_limit, self.default_limit)
        )
        if effective_limit <= 0:
            effective_limit = self.default_limit
        _clamp_limit(stmt, effective_limit)
        return stmt.sql(dialect="postgres")
