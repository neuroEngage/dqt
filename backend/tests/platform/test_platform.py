"""Tests for dq.platform (T0.2-T0.6)."""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime
from io import StringIO
from unittest.mock import patch

import pytest
from pydantic import SecretStr
from sqlalchemy import String
from sqlalchemy.orm import Mapped, mapped_column

from dq.contracts.enums import ErrorCode
from dq.platform import (
    Base,
    ConfigError,
    FixedClock,
    SystemClock,
    TimestampMixin,
    bind_job_id,
    bind_request_id,
    canonical_json,
    clear_log_context,
    configure_logging,
    create_metadata_engine,
    create_session_factory,
    get_logger,
    load_settings,
    new_id,
    not_found,
    redact_string,
    redact_value,
    session_scope,
    sha256_canonical,
)


@pytest.mark.unit
def test_config_missing_env_vars_and_empty_secret_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DQ_METADATA_DB_URL", raising=False)
    monkeypatch.delenv("DQ_SECRET_KEYS", raising=False)
    with pytest.raises(ConfigError) as exc_info:
        load_settings()
    msg = str(exc_info.value)
    assert "DQ_METADATA_DB_URL" in msg
    assert "DQ_SECRET_KEYS" in msg

    monkeypatch.setenv("DQ_METADATA_DB_URL", "sqlite:///:memory:")
    monkeypatch.setenv("DQ_SECRET_KEYS", "   ")
    with pytest.raises(ConfigError) as exc_info2:
        load_settings()
    assert "DQ_SECRET_KEYS" in str(exc_info2.value)


@pytest.mark.unit
def test_config_secrets_absent_from_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DQ_METADATA_DB_URL", "postgresql+psycopg://u:supersecret@localhost/db")
    monkeypatch.setenv("DQ_SECRET_KEYS", "k1,k2")
    settings = load_settings()
    assert "supersecret" not in repr(settings)
    assert "k1" not in repr(settings)
    assert settings.parsed_secret_keys() == ["k1", "k2"]


@pytest.mark.unit
def test_errors_envelope_and_status() -> None:
    err = not_found("dataset", "d123")
    assert err.code == ErrorCode.NOT_FOUND
    assert err.http_status == 404
    env = err.to_dict(request_id="req-1")
    assert env == {
        "code": "NOT_FOUND",
        "message": "dataset not found",
        "details": {"resource": "dataset", "id": "d123"},
        "request_id": "req-1",
    }


@pytest.mark.unit
def test_clock_never_drifts_and_system_clock_utc() -> None:
    clk = FixedClock(datetime(2026, 5, 1, 12, 0, 0, tzinfo=UTC))
    t1 = clk.now()
    t2 = clk.now()
    assert t1 == t2
    clk.advance(seconds=30)
    assert (clk.now() - t1).total_seconds() == 30.0
    assert SystemClock().now().tzinfo == UTC


@pytest.mark.unit
def test_ids_are_sortable_and_unique() -> None:
    ids = [new_id() for _ in range(200)]
    assert len(set(ids)) == 200
    assert ids == sorted(ids)


@pytest.mark.unit
def test_canonical_json_stable_across_keys_and_floats() -> None:
    a = {"b": 1.0, "a": {"y": -0.0, "x": 2}}
    b = {"a": {"x": 2.0, "y": 0}, "b": 1}
    assert canonical_json(a) == canonical_json(b)
    assert sha256_canonical(a) == sha256_canonical(b)

    with pytest.raises(ValueError):
        canonical_json({"x": math.nan})
    with pytest.raises(ValueError):
        canonical_json({"x": math.inf})


@pytest.mark.unit
def test_logging_redaction_and_non_sensitive_text() -> None:
    assert redact_string("normal message 12345 with id 550e8400-e29b-41d4-a716-446655440000") == (
        "normal message 12345 with id 550e8400-e29b-41d4-a716-446655440000"
    )
    assert "alice@example.com" not in redact_string("user alice@example.com logged in")
    assert "4111111111111111" not in redact_string("card 4111111111111111")
    assert "mysecret" not in redact_string("postgresql+psycopg://user:mysecret@db:5432/app")
    assert "tok123456789" not in redact_string("Bearer tok123456789")

    redacted = redact_value({"password": "p1", "secret": SecretStr("s1"), "note": "ok"})
    assert redacted["password"] == "***REDACTED***"
    assert redacted["secret"] == "***REDACTED***"
    assert redacted["note"] == "ok"

    buf = StringIO()
    configure_logging()
    bind_request_id("req-99")
    bind_job_id("job-77")
    with patch("sys.stdout", buf):
        log = get_logger("test")
        log.info("login", password="pw", email="bob@corp.com")
    clear_log_context()
    line = json.loads(buf.getvalue().strip())
    assert line["request_id"] == "req-99"
    assert line["job_id"] == "job-77"
    assert line["password"] == "***REDACTED***"
    assert "bob@corp.com" not in line["email"]


class _SampleRow(Base, TimestampMixin):
    __tablename__ = "sample_rows_test"
    id: Mapped[str] = mapped_column(String(32), primary_key=True)


@pytest.mark.unit
def test_db_engine_and_session_scope() -> None:
    engine = create_metadata_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with session_scope(factory) as s:
        s.add(_SampleRow(id="r1"))
    with session_scope(factory) as s:
        row = s.get(_SampleRow, "r1")
        assert row is not None
        assert row.created_at is not None
