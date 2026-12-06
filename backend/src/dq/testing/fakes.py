"""In-memory fakes for every cross-module port in dq.contracts.ports."""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

import duckdb
import polars as pl

from dq.contracts.enums import Environment, ErrorCode, JobStatus, Permission, Role, SourceKind
from dq.contracts.models import (
    AuditEvent,
    ColumnInfo,
    ConnectionTestResult,
    DatasetRef,
    Id,
    JobInfo,
    Page,
    Principal,
    Relationship,
    TableInfo,
)
from dq.platform.clock import FixedClock
from dq.platform.errors import AppError, forbidden, maker_checker_violation, not_found
from dq.platform.hashing import sha256_canonical
from dq.platform.ids import new_id

FakeClock = FixedClock

_ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.SOURCE_MANAGER: frozenset(
        {
            Permission.CONNECTION_MANAGE,
            Permission.DATASET_REGISTER,
            Permission.DATASET_READ,
            Permission.PROFILE_RUN,
            Permission.ASSESS_RUN,
            Permission.COMPARE_RUN,
            Permission.REPORT_READ,
            Permission.REPORT_GENERATE,
        }
    ),
    Role.ANALYST: frozenset(
        {
            Permission.DATASET_READ,
            Permission.PROFILE_RUN,
            Permission.ASSESS_RUN,
            Permission.ISSUE_DISPOSITION,
            Permission.QUERY_RUN,
            Permission.FIX_PROPOSE,
            Permission.COMPARE_RUN,
            Permission.REPORT_READ,
            Permission.REPORT_GENERATE,
        }
    ),
    Role.DATA_STEWARD: frozenset(
        {
            Permission.DATASET_READ,
            Permission.PROFILE_RUN,
            Permission.ASSESS_RUN,
            Permission.ISSUE_DISPOSITION,
            Permission.QUERY_RUN,
            Permission.FIX_PROPOSE,
            Permission.FIX_APPROVE,
            Permission.FIX_REVERT,
            Permission.COMPARE_RUN,
            Permission.REPORT_READ,
            Permission.REPORT_GENERATE,
            Permission.REPORT_EXPORT_ROWS,
        }
    ),
    Role.VIEWER: frozenset(
        {
            Permission.DATASET_READ,
            Permission.REPORT_READ,
        }
    ),
}


class FakeSecretVault:
    """Reversible in-memory vault (base64-tagged, not for production)."""

    _PREFIX = "fakevault:v1:"

    def encrypt(self, plaintext: str) -> str:
        encoded = base64.urlsafe_b64encode(plaintext.encode("utf-8")).decode("ascii")
        return f"{self._PREFIX}{encoded}"

    def decrypt(self, token: str) -> str:
        if not token.startswith(self._PREFIX):
            raise AppError(ErrorCode.VALIDATION_ERROR, "Invalid secret token")
        raw = token[len(self._PREFIX) :]
        return base64.urlsafe_b64decode(raw.encode("ascii")).decode("utf-8")


class FakeAuthorizer:
    """In-memory Authorizer enforcing RBAC and maker-checker."""

    def require(
        self,
        principal: Principal,
        permission: Permission,
        *,
        environment: Environment | None = None,
    ) -> None:
        if environment == Environment.PRODUCTION and permission == Permission.FIX_APPROVE:
            if Role.DATA_STEWARD not in principal.roles:
                raise forbidden(f"Production approval requires {Role.DATA_STEWARD.value}")
            return
        if principal.is_admin:
            return
        for role in principal.roles:
            if permission in _ROLE_PERMISSIONS.get(role, frozenset()):
                return
        raise forbidden(f"Missing permission: {permission.value}")

    def require_distinct_actor(self, maker_id: Id, checker_id: Id) -> None:
        if maker_id == checker_id:
            raise maker_checker_violation()


class FakeAuditLog:
    """Append-only in-memory hash-chained audit log."""

    def __init__(self) -> None:
        self._events: list[AuditEvent] = []

    @property
    def events(self) -> list[AuditEvent]:
        return list(self._events)

    def record(self, event: AuditEvent) -> AuditEvent:
        prev_hash = self._events[-1].hash if self._events else None
        payload = {
            "event_id": event.event_id,
            "at": event.at.isoformat(),
            "actor_id": event.actor_id,
            "workspace_id": event.workspace_id,
            "action": event.action,
            "target_type": event.target_type,
            "target_id": event.target_id,
            "detail": event.detail,
            "prev_hash": prev_hash,
        }
        digest = sha256_canonical(payload)
        stored = event.model_copy(update={"prev_hash": prev_hash, "hash": digest})
        self._events.append(stored)
        return stored

    def verify_chain(self) -> bool:
        prev_hash: str | None = None
        for ev in self._events:
            if ev.prev_hash != prev_hash:
                return False
            payload = {
                "event_id": ev.event_id,
                "at": ev.at.isoformat(),
                "actor_id": ev.actor_id,
                "workspace_id": ev.workspace_id,
                "action": ev.action,
                "target_type": ev.target_type,
                "target_id": ev.target_id,
                "detail": ev.detail,
                "prev_hash": prev_hash,
            }
            if ev.hash != sha256_canonical(payload):
                return False
            prev_hash = ev.hash
        return True

    def tamper(self, index: int, **updates: Any) -> None:
        """Test helper to simulate tampering with a stored event."""
        self._events[index] = self._events[index].model_copy(update=updates)


class FakeProgressReporter:
    """Records progress updates and supports cooperative cancellation."""

    def __init__(self, *, cancel_after: int | None = None) -> None:
        self.updates: list[tuple[float, str]] = []
        self._cancelled = False
        self._cancel_after = cancel_after

    def report(self, pct: float, message: str = "") -> None:
        self.updates.append((pct, message))
        if self._cancel_after is not None and len(self.updates) >= self._cancel_after:
            self._cancelled = True

    def cancel(self) -> None:
        self._cancelled = True

    def cancelled(self) -> bool:
        return self._cancelled


class FakeJobRunner:
    """In-memory JobRunner supporting idempotency, handlers, and cancellation."""

    def __init__(self) -> None:
        self._jobs: dict[Id, JobInfo] = {}
        self._idempotency: dict[str, Id] = {}
        self._handlers: dict[
            str, Callable[[dict[str, Any], ProgressReporterProtocol], str | None]
        ] = {}

    def register_handler(
        self,
        kind: str,
        fn: Callable[[dict[str, Any], ProgressReporterProtocol], str | None],
    ) -> None:
        self._handlers[kind] = fn

    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        source_id: Id | None = None,
        idempotency_key: str | None = None,
    ) -> Id:
        _ = source_id
        if idempotency_key is not None and idempotency_key in self._idempotency:
            return self._idempotency[idempotency_key]

        job_id = new_id()
        if idempotency_key is not None:
            self._idempotency[idempotency_key] = job_id

        handler = self._handlers.get(kind)
        if handler is None:
            self._jobs[job_id] = JobInfo(
                job_id=job_id,
                kind=kind,
                status=JobStatus.QUEUED,
                progress_pct=0.0,
            )
            return job_id

        reporter = FakeProgressReporter()
        self._jobs[job_id] = JobInfo(job_id=job_id, kind=kind, status=JobStatus.RUNNING)
        try:
            result_ref = handler(payload, reporter)
            status = JobStatus.CANCELLED if reporter.cancelled() else JobStatus.SUCCEEDED
            self._jobs[job_id] = JobInfo(
                job_id=job_id,
                kind=kind,
                status=status,
                progress_pct=100.0 if status == JobStatus.SUCCEEDED else 0.0,
                result_ref=result_ref,
            )
        except AppError as exc:
            self._jobs[job_id] = JobInfo(
                job_id=job_id,
                kind=kind,
                status=JobStatus.FAILED,
                error_code=exc.code.value,
                message=exc.message,
            )
        return job_id

    def get(self, job_id: Id) -> JobInfo:
        if job_id not in self._jobs:
            raise not_found("job", job_id)
        return self._jobs[job_id]

    def cancel(self, job_id: Id) -> None:
        job = self.get(job_id)
        if job.status in (JobStatus.QUEUED, JobStatus.RUNNING):
            self._jobs[job_id] = job.model_copy(update={"status": JobStatus.CANCELLED})


class FakeSourceConnector:
    """In-memory SourceConnector backed by Polars DataFrames and DuckDB SQL."""

    def __init__(
        self,
        tables: dict[str, pl.DataFrame] | None = None,
        *,
        columns_meta: dict[str, list[ColumnInfo]] | None = None,
        relationships_list: list[Relationship] | None = None,
        has_write_privileges: bool = False,
    ) -> None:
        self._tables: dict[str, pl.DataFrame] = tables or {}
        self._columns_meta = columns_meta or {}
        self._relationships = relationships_list or []
        self._has_write_privileges = has_write_privileges
        self.closed = False

    def add_table(self, full_name: str, df: pl.DataFrame) -> None:
        self._tables[full_name] = df

    def test(self) -> ConnectionTestResult:
        return ConnectionTestResult(
            ok=True,
            server_version="PostgreSQL 16.0 (fake)",
            latency_ms=1,
            ssl_in_use=True,
            has_write_privileges=self._has_write_privileges,
        )

    def list_schemas(self) -> list[str]:
        schemas = {name.split(".", 1)[0] if "." in name else "public" for name in self._tables}
        return sorted(schemas)

    def list_tables(
        self,
        *,
        schema: str | None,
        search: str | None,
        sort: str,
        offset: int,
        limit: int,
    ) -> Page[TableInfo]:
        items: list[TableInfo] = []
        for full_name, df in self._tables.items():
            sch, tbl = full_name.split(".", 1) if "." in full_name else ("public", full_name)
            if schema and sch != schema:
                continue
            if search and search.lower() not in tbl.lower():
                continue
            items.append(
                TableInfo(
                    schema_name=sch,
                    name=tbl,
                    row_estimate=df.height,
                    size_bytes=int(df.estimated_size()),
                    column_count=df.width,
                )
            )
        if sort == "rows":
            items.sort(key=lambda t: t.row_estimate or 0, reverse=True)
        elif sort == "size":
            items.sort(key=lambda t: t.size_bytes or 0, reverse=True)
        else:
            items.sort(key=lambda t: (t.schema_name, t.name))
        total = len(items)
        return Page(items=items[offset : offset + limit], total=total, offset=offset, limit=limit)

    def columns(self, schema: str, table: str) -> list[ColumnInfo]:
        key = f"{schema}.{table}"
        if key in self._columns_meta:
            return self._columns_meta[key]
        df = self._tables.get(key)
        if df is None:
            df = self._tables.get(table)
        if df is None:
            raise not_found("table", key)
        return [
            ColumnInfo(name=col, data_type=str(dtype), nullable=True)
            for col, dtype in df.schema.items()
        ]

    def relationships(self, schema: str | None = None) -> list[Relationship]:
        if schema is None:
            return list(self._relationships)
        return [
            r
            for r in self._relationships
            if r.from_table.startswith(f"{schema}.") or r.to_table.startswith(f"{schema}.")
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
        _ = (params, timeout_s, trusted)
        con = duckdb.connect(database=":memory:")
        try:
            for full_name, df in self._tables.items():
                if "." in full_name:
                    sch, tbl = full_name.split(".", 1)
                    con.execute(f'CREATE SCHEMA IF NOT EXISTS "{sch}"')
                    con.register(f"__tmp_{sch}_{tbl}", df.to_arrow())
                    view_sql = f'CREATE OR REPLACE VIEW "{sch}"."{tbl}" AS SELECT * FROM "__tmp_{sch}_{tbl}"'  # noqa: E501, S608  # nosec B608
                    con.execute(view_sql)
                else:
                    con.register(full_name, df.to_arrow())
            arrow_tbl = con.sql(sql).to_arrow_table()
            out = pl.from_arrow(arrow_tbl)
            if not isinstance(out, pl.DataFrame):
                raise RuntimeError("Expected Polars DataFrame from DuckDB arrow table")
            return out.head(limit)
        finally:
            con.close()

    def close(self) -> None:
        self.closed = True


class FakeDatasetReader:
    """In-memory DatasetReader backed by registered DataFrames or Parquet files."""

    def __init__(self, frames: dict[Id, pl.DataFrame] | None = None) -> None:
        self._frames: dict[Id, pl.DataFrame] = frames or {}

    def register(self, dataset_id: Id, df: pl.DataFrame) -> None:
        self._frames[dataset_id] = df

    def scan(self, ref: DatasetRef) -> pl.LazyFrame:
        if ref.kind == SourceKind.FILE and ref.relation.endswith(".parquet"):
            return pl.scan_parquet(ref.relation)
        if ref.dataset_id in self._frames:
            return self._frames[ref.dataset_id].lazy()
        raise not_found("dataset", ref.dataset_id)

    def sample(
        self,
        ref: DatasetRef,
        columns: list[str] | None,
        limit: int,
        seed: int,
    ) -> pl.DataFrame:
        lf = self.scan(ref)
        if columns:
            lf = lf.select(columns)
        df = lf.collect()
        if df.height <= limit:
            return df
        return df.sample(n=limit, seed=seed, shuffle=True)


# Alias for type checking without importing Protocol under runtime name collision
ProgressReporterProtocol = FakeProgressReporter
