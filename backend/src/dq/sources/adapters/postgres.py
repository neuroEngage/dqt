"""PostgreSQL SourceConnector, bounded pool cache, error mapping, and pg_catalog reflection."""

from __future__ import annotations

import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import polars as pl
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from dq.contracts.enums import ErrorCode
from dq.contracts.models import (
    ColumnInfo,
    ConnectionTestResult,
    Page,
    Relationship,
    TableInfo,
)
from dq.platform.errors import AppError
from dq.platform.logging import get_logger
from dq.sources.domain.catalog_types import normalize_row_estimate
from dq.sources.domain.host_policy import (
    HostPolicyConfig,
    ResolverFn,
    default_dns_resolver,
    resolve_and_validate_host,
)
from dq.sources.domain.sql_guard import SQLGuard

_log = get_logger(__name__)

_PG_KIND_MAP: dict[str, str] = {
    "r": "table",
    "p": "partitioned_table",
    "v": "view",
    "m": "materialized_view",
    "f": "foreign_table",
}


@dataclass(frozen=True, slots=True)
class PostgresConfig:
    """Connection parameters for a PostgreSQL source."""

    connection_id: str
    host: str
    port: int
    database: str
    username: str
    password: str
    require_ssl: bool = True
    verify_cert: bool = True
    ssl_ca_pem: str | None = None
    statement_timeout_ms: int = 30_000
    idle_timeout_ms: int = 60_000
    application_name: str = "dq-workbench"
    pool_size: int = 3
    max_overflow: int = 2
    pool_timeout_s: int = 10
    host_policy: HostPolicyConfig = field(default_factory=HostPolicyConfig)

    def sslmode(self) -> str:
        """Map UI SSL toggles to libpq ``sslmode`` (default ``verify-full``)."""
        if not self.require_ssl:
            return "disable"
        if self.verify_cert:
            return "verify-full"
        return "require"


def _map_ssl_error(msg: str) -> AppError:
    if "hostname" in msg or "does not match" in msg or "subject alternative name" in msg:
        return AppError(ErrorCode.SSL_CERT_VERIFY_FAILED, "SSL certificate hostname mismatch")
    if "expired" in msg or "not yet valid" in msg:
        return AppError(ErrorCode.SSL_CERT_VERIFY_FAILED, "SSL certificate has expired")
    if (
        "verify failed" in msg
        or "self-signed" in msg
        or "unknown ca" in msg
        or "local issuer" in msg
    ):
        return AppError(
            ErrorCode.SSL_CERT_VERIFY_FAILED,
            "SSL certificate could not be verified (untrusted CA)",
        )
    return AppError(ErrorCode.SSL_CERT_VERIFY_FAILED, "SSL connection verification failed")


def map_pg_error(exc: Exception) -> AppError:
    """Map a PostgreSQL / SQLAlchemy / network exception to a stable ``AppError``.

    Never includes credentials or raw SQL in the returned message or details.
    """
    if isinstance(exc, AppError):
        return exc

    orig = getattr(exc, "orig", exc)
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    msg = str(orig).lower()
    err: AppError | None = None

    if sqlstate == "57014" or "canceling statement due to statement timeout" in msg:
        err = AppError(ErrorCode.QUERY_TIMEOUT, "Query exceeded statement timeout")
    elif sqlstate in ("28P01", "28000") or "password authentication failed" in msg:
        err = AppError(ErrorCode.AUTH_FAILED, "Authentication failed for PostgreSQL user")
    elif sqlstate == "3D000" or ("database" in msg and "does not exist" in msg):
        err = AppError(ErrorCode.DATABASE_NOT_FOUND, "Target PostgreSQL database does not exist")
    elif sqlstate == "42501" or "permission denied" in msg:
        err = AppError(
            ErrorCode.FORBIDDEN,
            "Insufficient PostgreSQL privileges for this operation",
        )
    elif "ssl" in msg or "certificate" in msg or "tls" in msg:
        err = _map_ssl_error(msg)
    elif isinstance(exc, (SATimeoutError, TimeoutError)) or "timeout expired" in msg:
        err = AppError(ErrorCode.CONNECTION_TIMEOUT, "Timed out connecting to PostgreSQL host")
    elif isinstance(exc, (socket.gaierror, ConnectionRefusedError, OSError)) or any(
        needle in msg
        for needle in (
            "could not translate host name",
            "name or service not known",
            "connection refused",
            "network is unreachable",
            "no route to host",
        )
    ):
        err = AppError(ErrorCode.HOST_UNREACHABLE, "PostgreSQL host is unreachable")

    return err or AppError(ErrorCode.HOST_UNREACHABLE, "PostgreSQL connection or query error")


class PoolManager:
    """Thread-safe bounded SQLAlchemy engine cache keyed by ``connection_id``."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engines: dict[str, Engine] = {}

    def get_or_create(
        self,
        cfg: PostgresConfig,
        *,
        resolver: ResolverFn = default_dns_resolver,
    ) -> Engine:
        with self._lock:
            existing = self._engines.get(cfg.connection_id)
            if existing is not None:
                return existing

            resolved = resolve_and_validate_host(
                cfg.host,
                cfg.port,
                policy=cfg.host_policy,
                resolver=resolver,
            )
            url = URL.create(
                drivername="postgresql+psycopg",
                username=cfg.username,
                password=cfg.password,
                host=resolved.hostname,
                port=cfg.port,
                database=cfg.database,
            )
            connect_args: dict[str, Any] = {
                "sslmode": cfg.sslmode(),
                "hostaddr": resolved.ip_address,
                "connect_timeout": max(1, cfg.pool_timeout_s),
            }
            engine = create_engine(
                url,
                pool_size=cfg.pool_size,
                max_overflow=cfg.max_overflow,
                pool_timeout=cfg.pool_timeout_s,
                pool_pre_ping=True,
                connect_args=connect_args,
                future=True,
            )

            @event.listens_for(engine, "connect")
            def _on_connect(dbapi_conn: Any, _record: Any) -> None:
                cursor = dbapi_conn.cursor()
                try:
                    cursor.execute("SET default_transaction_read_only = on")
                    cursor.execute(f"SET statement_timeout = {int(cfg.statement_timeout_ms)}")
                    cursor.execute(
                        f"SET idle_in_transaction_session_timeout = {int(cfg.idle_timeout_ms)}"
                    )
                    safe_app = cfg.application_name.replace("'", "''")[:64]
                    cursor.execute(f"SET application_name = '{safe_app}'")
                finally:
                    cursor.close()

            self._engines[cfg.connection_id] = engine
            return engine

    def dispose(self, connection_id: str) -> None:
        with self._lock:
            engine = self._engines.pop(connection_id, None)
        if engine is not None:
            engine.dispose()

    def dispose_all(self) -> None:
        with self._lock:
            engines = list(self._engines.values())
            self._engines.clear()
        for engine in engines:
            engine.dispose()


_DEFAULT_POOL_MANAGER = PoolManager()


class PostgresConnector:
    """Read-only PostgreSQL ``SourceConnector`` with pg_catalog reflection."""

    def __init__(
        self,
        config: PostgresConfig,
        *,
        pool_manager: PoolManager | None = None,
        resolver: ResolverFn = default_dns_resolver,
        sql_guard: SQLGuard | None = None,
    ) -> None:
        self._cfg = config
        self._pools = pool_manager or _DEFAULT_POOL_MANAGER
        self._resolver = resolver
        self._guard = sql_guard or SQLGuard()
        self.warnings: list[str] = []

    def _engine(self) -> Engine:
        return self._pools.get_or_create(self._cfg, resolver=self._resolver)

    def test(self) -> ConnectionTestResult:
        """Test connectivity, SSL status, latency, and whether the user holds write privileges."""
        start = time.perf_counter()
        try:
            engine = self._engine()
            with engine.connect() as conn:
                version = str(conn.execute(text("SELECT version()")).scalar_one())
                ssl_in_use = bool(
                    conn.execute(
                        text(
                            "SELECT COALESCE("
                            "(SELECT ssl FROM pg_stat_ssl WHERE pid = pg_backend_pid()), "
                            "false)"
                        )
                    ).scalar_one()
                )
                has_write = bool(
                    conn.execute(
                        text(
                            """
                            SELECT EXISTS (
                                SELECT 1 FROM pg_roles
                                WHERE rolname = current_user AND rolsuper
                            ) OR EXISTS (
                                SELECT 1 FROM information_schema.table_privileges
                                WHERE grantee = current_user
                                  AND table_schema NOT IN ('pg_catalog', 'information_schema')
                                  AND privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
                            ) OR EXISTS (
                                SELECT 1 FROM pg_namespace
                                WHERE nspname NOT IN ('pg_catalog', 'information_schema')
                                  AND nspname NOT LIKE 'pg_toast%'
                                  AND has_schema_privilege(oid, 'CREATE')
                            )
                            """
                        )
                    ).scalar_one()
                )
            latency_ms = int((time.perf_counter() - start) * 1000)
            return ConnectionTestResult(
                ok=True,
                server_version=version,
                latency_ms=latency_ms,
                ssl_in_use=ssl_in_use,
                has_write_privileges=has_write,
            )
        except Exception as exc:
            err = map_pg_error(exc)
            return ConnectionTestResult(
                ok=False,
                latency_ms=int((time.perf_counter() - start) * 1000),
                error_code=err.code.value,
                error_message=err.message,
            )

    def list_schemas(self) -> list[str]:
        """List readable non-system schemas; unreadable schemas are skipped with a warning."""
        sql = text(
            """
            SELECT nspname, has_schema_privilege(oid, 'USAGE') AS can_read
            FROM pg_namespace
            WHERE nspname NOT IN ('pg_catalog', 'information_schema')
              AND nspname NOT LIKE 'pg_toast%'
              AND nspname NOT LIKE 'pg_temp_%'
            ORDER BY nspname
            """
        )
        try:
            with self._engine().connect() as conn:
                rows = conn.execute(sql).all()
        except SQLAlchemyError as exc:
            raise map_pg_error(exc) from exc

        readable: list[str] = []
        for nspname, can_read in rows:
            if can_read:
                readable.append(str(nspname))
            else:
                msg = f"Schema '{nspname}' skipped: insufficient USAGE privilege"
                self.warnings.append(msg)
                _log.warning("schema_skipped", schema=nspname)
        return readable

    def list_tables_with_kinds(
        self,
        *,
        schema: str | None = None,
        search: str | None = None,
        sort: str = "name",
        offset: int = 0,
        limit: int = 50,
    ) -> tuple[Page[TableInfo], dict[tuple[str, str], str]]:
        """Reflect tables/views/partitioned parents via ``pg_catalog`` with server-side paging."""
        filters = [
            "n.nspname NOT IN ('pg_catalog', 'information_schema')",
            "n.nspname NOT LIKE 'pg_toast%'",
            "n.nspname NOT LIKE 'pg_temp_%'",
            "has_schema_privilege(n.oid, 'USAGE')",
            "c.relkind IN ('r', 'p', 'v', 'm', 'f')",
            "NOT c.relispartition",
        ]
        params: dict[str, Any] = {"offset": offset, "limit": limit}
        if schema:
            filters.append("n.nspname = :schema")
            params["schema"] = schema
        if search:
            filters.append("c.relname ILIKE :search")
            params["search"] = f"%{search}%"

        where_sql = " AND ".join(filters)
        order_sql = {
            "rows": "row_est DESC NULLS LAST, n.nspname, c.relname",
            "size": "size_bytes DESC NULLS LAST, n.nspname, c.relname",
        }.get(sort, "n.nspname, c.relname")

        query = text(
            f"""
            WITH rels AS (
                SELECT
                    n.nspname AS schema_name,
                    c.relname AS table_name,
                    c.relkind AS relkind,
                    CASE
                        WHEN c.relkind = 'p' THEN (
                            SELECT CASE WHEN COUNT(*) = 0 THEN -1
                                   ELSE COALESCE(SUM(GREATEST(ch.reltuples, 0)), 0) END
                            FROM pg_inherits inh
                            JOIN pg_class ch ON ch.oid = inh.inhrelid
                            WHERE inh.inhparent = c.oid
                        )
                        ELSE c.reltuples
                    END AS row_est,
                    CASE
                        WHEN c.relkind = 'p' THEN (
                            SELECT COALESCE(SUM(pg_total_relation_size(inh.inhrelid)), 0)
                            FROM pg_inherits inh
                            WHERE inh.inhparent = c.oid
                        )
                        ELSE pg_total_relation_size(c.oid)
                    END AS size_bytes,
                    (
                        SELECT COUNT(*) FROM pg_attribute a
                        WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped
                    ) AS col_count
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE {where_sql}
            )
            SELECT schema_name, table_name, relkind, row_est, size_bytes, col_count,
                   COUNT(*) OVER() AS total_count
            FROM rels
            ORDER BY {order_sql}
            OFFSET :offset LIMIT :limit
            """  # noqa: S608  # nosec B608
        )
        try:
            with self._engine().connect() as conn:
                rows = conn.execute(query, params).all()
        except SQLAlchemyError as exc:
            raise map_pg_error(exc) from exc

        total = int(rows[0].total_count) if rows else 0
        items: list[TableInfo] = []
        kinds: dict[tuple[str, str], str] = {}
        for row in rows:
            sch = str(row.schema_name)
            tbl = str(row.table_name)
            items.append(
                TableInfo(
                    schema_name=sch,
                    name=tbl,
                    row_estimate=normalize_row_estimate(row.row_est),
                    size_bytes=int(row.size_bytes) if row.size_bytes is not None else None,
                    column_count=int(row.col_count) if row.col_count is not None else None,
                )
            )
            kinds[(sch, tbl)] = _PG_KIND_MAP.get(str(row.relkind), "table")
        return Page(items=items, total=total, offset=offset, limit=limit), kinds

    def list_tables(
        self,
        *,
        schema: str | None,
        search: str | None,
        sort: str,
        offset: int,
        limit: int,
    ) -> Page[TableInfo]:
        page, _ = self.list_tables_with_kinds(
            schema=schema, search=search, sort=sort, offset=offset, limit=limit
        )
        return page

    def columns(self, schema: str, table: str) -> list[ColumnInfo]:
        """Reflect columns, PKs, unique constraints, and FKs for ``schema.table``."""
        sql = text(
            """
            SELECT
                a.attname AS col_name,
                pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
                NOT a.attnotnull AS nullable,
                EXISTS (
                    SELECT 1 FROM pg_constraint con
                    WHERE con.conrelid = c.oid
                      AND con.contype = 'p'
                      AND a.attnum = ANY(con.conkey)
                ) AS is_pk,
                EXISTS (
                    SELECT 1 FROM pg_index ix
                    WHERE ix.indrelid = c.oid
                      AND ix.indisunique
                      AND a.attnum = ANY(ix.indkey)
                ) AS is_unique,
                fk.ref_target AS fk_target
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid
            LEFT JOIN LATERAL (
                SELECT
                    rn.nspname || '.' || rc.relname || '.' || ra.attname AS ref_target
                FROM pg_constraint con
                JOIN pg_class rc ON rc.oid = con.confrelid
                JOIN pg_namespace rn ON rn.oid = rc.relnamespace
                JOIN LATERAL unnest(con.conkey, con.confkey)
                     AS cols(local_attnum, remote_attnum) ON cols.local_attnum = a.attnum
                JOIN pg_attribute ra
                     ON ra.attrelid = con.confrelid AND ra.attnum = cols.remote_attnum
                WHERE con.conrelid = c.oid AND con.contype = 'f'
                LIMIT 1
            ) fk ON TRUE
            WHERE n.nspname = :schema
              AND c.relname = :table
              AND a.attnum > 0
              AND NOT a.attisdropped
            ORDER BY a.attnum
            """
        )
        try:
            with self._engine().connect() as conn:
                rows = conn.execute(sql, {"schema": schema, "table": table}).all()
        except SQLAlchemyError as exc:
            raise map_pg_error(exc) from exc

        return [
            ColumnInfo(
                name=str(r.col_name),
                data_type=str(r.data_type),
                nullable=bool(r.nullable),
                is_pk=bool(r.is_pk),
                is_unique=bool(r.is_unique),
                is_fk=r.fk_target is not None,
                references=str(r.fk_target) if r.fk_target is not None else None,
            )
            for r in rows
        ]

    def relationships(self, schema: str | None = None) -> list[Relationship]:
        """Return declared foreign-key relationships (including composite and cross-schema)."""
        filter_sql = (
            "AND (fn.nspname = :schema OR tn.nspname = :schema)" if schema is not None else ""
        )
        sql = text(
            f"""
            SELECT
                fn.nspname || '.' || fc.relname AS from_table,
                ARRAY(
                    SELECT fa.attname
                    FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute fa ON fa.attrelid = con.conrelid AND fa.attnum = k.attnum
                    ORDER BY k.ord
                ) AS from_columns,
                tn.nspname || '.' || tc.relname AS to_table,
                ARRAY(
                    SELECT ta.attname
                    FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                    JOIN pg_attribute ta ON ta.attrelid = con.confrelid AND ta.attnum = k.attnum
                    ORDER BY k.ord
                ) AS to_columns
            FROM pg_constraint con
            JOIN pg_class fc ON fc.oid = con.conrelid
            JOIN pg_namespace fn ON fn.oid = fc.relnamespace
            JOIN pg_class tc ON tc.oid = con.confrelid
            JOIN pg_namespace tn ON tn.oid = tc.relnamespace
            WHERE con.contype = 'f'
              {filter_sql}
            ORDER BY from_table, to_table
            """  # noqa: S608  # nosec B608
        )
        params = {"schema": schema} if schema is not None else {}
        try:
            with self._engine().connect() as conn:
                rows = conn.execute(sql, params).all()
        except SQLAlchemyError as exc:
            raise map_pg_error(exc) from exc

        return [
            Relationship(
                from_table=str(r.from_table),
                from_columns=[str(c) for c in r.from_columns],
                to_table=str(r.to_table),
                to_columns=[str(c) for c in r.to_columns],
                inferred=False,
            )
            for r in rows
        ]

    def run_readonly(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        limit: int,
        timeout_s: int,
        trusted: bool = False,
    ) -> pl.DataFrame:
        """Execute a read-only SQL query and return a Polars DataFrame."""
        effective_sql = sql if trusted else self._guard.validate(sql, max_limit=limit)
        timeout_ms = max(1, int(timeout_s)) * 1000
        try:
            with self._engine().connect() as conn:
                conn.execute(text(f"SET LOCAL statement_timeout = {timeout_ms}"))
                result = conn.execute(text(effective_sql), params or {})
                col_names = list(result.keys())
                raw_rows = result.fetchmany(limit)
        except SQLAlchemyError as exc:
            raise map_pg_error(exc) from exc

        if not col_names:
            return pl.DataFrame()
        data = {col: [row[idx] for row in raw_rows] for idx, col in enumerate(col_names)}
        return pl.DataFrame(data)

    def close(self) -> None:
        """Dispose the cached pool for this connection."""
        self._pools.dispose(self._cfg.connection_id)
