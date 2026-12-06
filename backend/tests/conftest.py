"""Shared pytest fixtures and DuckDB SQL helper (T10.2)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import duckdb
import polars as pl
import pytest

from dq.testing.fakes import (
    FakeAuditLog,
    FakeAuthorizer,
    FakeClock,
    FakeDatasetReader,
    FakeJobRunner,
    FakeSecretVault,
    FakeSourceConnector,
)
from tests.golden.generate import generate_golden_data


@pytest.fixture(scope="session")
def golden_bundle() -> tuple[dict[str, pl.DataFrame], dict[str, Any]]:
    """Deterministic 5,000-row golden dataset bundle + expected manifest."""
    return generate_golden_data(rows=5000, seed=42)


@pytest.fixture(scope="session")
def golden_frame(golden_bundle: tuple[dict[str, pl.DataFrame], dict[str, Any]]) -> pl.DataFrame:
    """Default golden customers DataFrame."""
    frames, _ = golden_bundle
    return frames["customers"]


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC))


@pytest.fixture
def vault() -> FakeSecretVault:
    return FakeSecretVault()


@pytest.fixture
def authorizer() -> FakeAuthorizer:
    return FakeAuthorizer()


@pytest.fixture
def audit_log() -> FakeAuditLog:
    return FakeAuditLog()


@pytest.fixture
def job_runner() -> FakeJobRunner:
    return FakeJobRunner()


@pytest.fixture
def dataset_reader() -> FakeDatasetReader:
    return FakeDatasetReader()


@pytest.fixture
def source_connector() -> FakeSourceConnector:
    return FakeSourceConnector()


def run_duckdb_sql(df: pl.DataFrame, sql: str, table_name: str = "data") -> pl.DataFrame:
    """Execute SQL over a Polars DataFrame using DuckDB and return a Polars DataFrame."""
    con = duckdb.connect(database=":memory:")
    try:
        con.register(table_name, df.to_arrow())
        out = pl.from_arrow(con.execute(sql).to_arrow_table())
        assert isinstance(out, pl.DataFrame)
        return out
    finally:
        con.close()
