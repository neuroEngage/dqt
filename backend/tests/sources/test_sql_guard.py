"""Tests for SQLGuard AST validation and LIMIT enforcement (T2.7)."""

from __future__ import annotations

import pytest

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError
from dq.sources.domain.sql_guard import SQLGuard


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_sql",
    [
        "",
        "   ",
        "SELECT 1; DROP TABLE x",
        "SELECT 1 /* ; DROP TABLE x */; DELETE FROM users",
        "SELECT 1 -- comment\n; DROP TABLE x",
        "WITH d AS (DELETE FROM users RETURNING *) SELECT * FROM d",
        "WITH u AS (UPDATE users SET name = 'x' RETURNING *) SELECT * FROM u",
        "SELECT * INTO new_table FROM users",
        "SELECT * FROM users FOR UPDATE",
        "SELECT * FROM users FOR SHARE",
        "COPY users TO '/tmp/out.csv'",
        "INSERT INTO users VALUES (1)",
        "UPDATE users SET a = 1",
        "DELETE FROM users",
        "DROP TABLE users",
        "SELECT pg_sleep(5)",
        "SELECT PG_SLEEP(5)",
        'SELECT "pg_sleep"(5)',
        'SELECT pg_catalog."pg_sleep"(5)',
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT lo_export(1234, '/tmp/x')",
        "SELECT dblink_exec('conn', 'DROP TABLE x')",
        "SELECT set_config('statement_timeout', '0', false)",
        "SELECT pg_terminate_backend(123)",
    ],
)
def test_sql_guard_rejects_dangerous_or_multi_statement_queries(bad_sql: str) -> None:
    guard = SQLGuard(default_limit=500)
    with pytest.raises(AppError) as exc_info:
        guard.validate(bad_sql)
    assert exc_info.value.code == ErrorCode.SQL_NOT_ALLOWED


@pytest.mark.unit
def test_sql_guard_rejects_non_utf8_and_oversized() -> None:
    guard = SQLGuard(max_length=50, default_limit=100)
    with pytest.raises(AppError) as exc_bytes:
        guard.validate(b"SELECT '\xff\xfe'")
    assert exc_bytes.value.code == ErrorCode.SQL_NOT_ALLOWED

    with pytest.raises(AppError) as exc_surrogate:
        guard.validate("SELECT '\ud800'")
    assert exc_surrogate.value.code == ErrorCode.SQL_NOT_ALLOWED

    with pytest.raises(AppError) as exc_len:
        guard.validate("SELECT " + "a, " * 30 + "b FROM t")
    assert exc_len.value.code == ErrorCode.SQL_NOT_ALLOWED


@pytest.mark.unit
def test_sql_guard_allows_semicolon_in_string_literal_and_clamps_limit() -> None:
    guard = SQLGuard(default_limit=100)

    # Semicolon inside string literal is allowed; LIMIT inserted
    out1 = guard.validate("SELECT 'a;b' AS txt FROM users")
    assert "'a;b'" in out1
    assert "LIMIT 100" in out1

    # Existing LIMIT larger than cap is clamped
    out2 = guard.validate("SELECT id FROM users LIMIT 999999", max_limit=50)
    assert "LIMIT 50" in out2

    # Smaller LIMIT is preserved
    out3 = guard.validate("SELECT id FROM users LIMIT 10", max_limit=50)
    assert "LIMIT 10" in out3

    # LIMIT ALL is clamped
    out4 = guard.validate("SELECT id FROM users LIMIT ALL", max_limit=25)
    assert "LIMIT 25" in out4
