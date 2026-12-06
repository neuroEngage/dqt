"""DatasetReader implementation for FILE (Parquet) and POSTGRESQL datasets (T2.9)."""

from __future__ import annotations

from collections.abc import Callable

import polars as pl
import sqlglot
from sqlglot import exp

from dq.contracts.enums import ErrorCode, SourceKind
from dq.contracts.models import DatasetRef, Id
from dq.contracts.ports import SourceConnector
from dq.platform.errors import AppError

ConnectorLookup = Callable[[Id], SourceConnector]


def _quote_pg_relation(relation: str) -> str:
    if "." in relation:
        schema, table = relation.split(".", 1)
        table_expr = exp.table_(table, db=schema)
    else:
        table_expr = exp.table_(relation)
    return table_expr.sql(dialect="postgres")


def _build_pg_sample_sql(
    relation: str,
    columns: list[str] | None,
    limit: int,
    seed: int,
    *,
    sample_pct: float = 10.0,
) -> str:
    quoted_rel = _quote_pg_relation(relation)
    cols_sql = ", ".join(exp.column(c).sql(dialect="postgres") for c in columns) if columns else "*"

    pct = max(0.01, min(100.0, sample_pct))
    safe_seed = int(seed)
    safe_limit = max(1, int(limit))
    # Use TABLESAMPLE SYSTEM ... REPEATABLE for deterministic, bounded-IO sampling
    return (
        f"SELECT {cols_sql} FROM {quoted_rel} "  # noqa: S608  # nosec B608
        f"TABLESAMPLE SYSTEM ({pct}) REPEATABLE ({safe_seed}) "
        f"LIMIT {safe_limit}"
    )


class DefaultDatasetReader:
    """Reads FILE datasets via ``pl.scan_parquet`` and POSTGRESQL via ``SourceConnector``."""

    def __init__(
        self,
        connector_lookup: ConnectorLookup | None = None,
        *,
        query_timeout_s: int = 30,
    ) -> None:
        self._connector_lookup = connector_lookup
        self._query_timeout_s = query_timeout_s

    def scan(self, ref: DatasetRef) -> pl.LazyFrame:
        """Scan a FILE dataset lazily from its Parquet path."""
        if ref.kind != SourceKind.FILE:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                "scan() is only supported for FILE datasets; "
                "use sample() or SQL pushdown for PostgreSQL",
                {"kind": ref.kind.value},
            )
        return pl.scan_parquet(ref.relation)

    def sample(
        self,
        ref: DatasetRef,
        columns: list[str] | None,
        limit: int,
        seed: int,
    ) -> pl.DataFrame:
        """Return a deterministic sample DataFrame for either FILE or POSTGRESQL datasets."""
        if limit <= 0:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Sample limit must be positive")

        if ref.kind == SourceKind.FILE:
            lf = self.scan(ref)
            if columns:
                lf = lf.select(columns)
            df = lf.collect()
            if df.height <= limit:
                return df
            return df.sample(n=limit, seed=seed, shuffle=True)

        if self._connector_lookup is None:
            raise AppError(
                ErrorCode.INTERNAL,
                "No SourceConnector lookup configured for PostgreSQL dataset",
            )

        connector = self._connector_lookup(ref.source_id)
        sql = _build_pg_sample_sql(ref.relation, columns, limit, seed)
        df = connector.run_readonly(
            sql,
            limit=limit,
            timeout_s=self._query_timeout_s,
            trusted=True,
        )
        # Fallback if TABLESAMPLE SYSTEM returned 0 rows on a very small table
        if df.height == 0:
            quoted_rel = _quote_pg_relation(ref.relation)
            cols_sql = (
                ", ".join(exp.column(c).sql(dialect="postgres") for c in columns)
                if columns
                else "*"
            )
            fallback_sql = f"SELECT {cols_sql} FROM {quoted_rel} LIMIT {int(limit)}"  # noqa: S608  # nosec B608
            # Validate generated SQL parses cleanly in sqlglot
            sqlglot.parse_one(fallback_sql, read="postgres")
            df = connector.run_readonly(
                fallback_sql,
                limit=limit,
                timeout_s=self._query_timeout_s,
                trusted=True,
            )
        return df
