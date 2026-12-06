"""Job repository port, in-memory implementation, and SQLAlchemy implementation."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.enums import JobStatus
from dq.contracts.models import Id, JobInfo
from dq.jobs.domain.payload import clamp_monotonic_progress
from dq.jobs.domain.pipelines import PipelineState
from dq.jobs.models import JobRecord
from dq.platform.db import session_scope
from dq.platform.errors import not_found


class JobEntry(BaseModel):
    """Full internal representation of a job stored by a repository."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: Id
    workspace_id: Id | None = None
    kind: str
    status: JobStatus = JobStatus.QUEUED
    payload: dict[str, Any] = Field(default_factory=dict)
    source_id: Id | None = None
    idempotency_key: str | None = None
    progress_pct: float = 0.0
    message: str = ""
    current_step: int = 0
    total_steps: int = 0
    error_code: str | None = None
    error_message: str | None = None
    result_ref: str | None = None
    cancel_requested: bool = False
    attempts: int = 0
    soft_timeout_s: float | None = None
    hard_timeout_s: float | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    heartbeat_at: datetime | None = None
    pipeline_state: PipelineState | None = None

    def to_info(self) -> JobInfo:
        """Convert to the public contracts ``JobInfo`` DTO."""
        return JobInfo(
            job_id=self.job_id,
            kind=self.kind,
            status=self.status,
            progress_pct=self.progress_pct,
            message=self.message,
            current_step=self.current_step,
            total_steps=self.total_steps,
            error_code=self.error_code,
            result_ref=self.result_ref,
        )


@runtime_checkable
class JobRepository(Protocol):
    """Persistence port for jobs."""

    def create(self, entry: JobEntry) -> tuple[JobEntry, bool]:
        """Persist a new job or return an existing one with the same idempotency_key.

        Returns ``(entry, created)`` where ``created`` is False on idempotency hit.
        """

    def get(self, job_id: Id) -> JobEntry:
        """Return the job or raise ``AppError(NOT_FOUND)``."""

    def get_by_idempotency_key(self, key: str) -> JobEntry | None:
        """Return the job matching *key* if it exists."""

    def update(self, job_id: Id, **changes: Any) -> JobEntry:
        """Apply field updates to an existing job, enforcing monotonic progress."""

    def update_progress(
        self,
        job_id: Id,
        pct: float,
        message: str = "",
        *,
        heartbeat_at: datetime | None = None,
    ) -> JobEntry:
        """Monotonically advance progress_pct and optionally update message/heartbeat."""

    def list_queued(self, *, source_id: Id | None = None) -> list[JobEntry]:
        """Return queued jobs ordered by job_id (creation order)."""

    def list_stale_running(self, *, cutoff: datetime) -> list[JobEntry]:
        """Return RUNNING jobs whose last heartbeat (or started_at) is before *cutoff*."""


class InMemoryJobRepository:
    """Thread-safe in-memory JobRepository for tests and local development."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._jobs: dict[Id, JobEntry] = {}
        self._by_key: dict[str, Id] = {}

    def create(self, entry: JobEntry) -> tuple[JobEntry, bool]:
        with self._lock:
            if entry.idempotency_key is not None and entry.idempotency_key in self._by_key:
                existing_id = self._by_key[entry.idempotency_key]
                return self._jobs[existing_id], False
            self._jobs[entry.job_id] = entry
            if entry.idempotency_key is not None:
                self._by_key[entry.idempotency_key] = entry.job_id
            return entry, True

    def get(self, job_id: Id) -> JobEntry:
        with self._lock:
            entry = self._jobs.get(job_id)
            if entry is None:
                raise not_found("job", job_id)
            return entry

    def get_by_idempotency_key(self, key: str) -> JobEntry | None:
        with self._lock:
            job_id = self._by_key.get(key)
            return self._jobs.get(job_id) if job_id is not None else None

    def update(self, job_id: Id, **changes: Any) -> JobEntry:
        with self._lock:
            current = self.get(job_id)
            if "progress_pct" in changes:
                changes["progress_pct"] = clamp_monotonic_progress(
                    current.progress_pct, changes["progress_pct"]
                )
            updated = current.model_copy(update=changes)
            self._jobs[job_id] = updated
            return updated

    def update_progress(
        self,
        job_id: Id,
        pct: float,
        message: str = "",
        *,
        heartbeat_at: datetime | None = None,
    ) -> JobEntry:
        with self._lock:
            current = self.get(job_id)
            new_pct = clamp_monotonic_progress(current.progress_pct, pct)
            updates: dict[str, Any] = {"progress_pct": new_pct}
            if message:
                updates["message"] = message
            if heartbeat_at is not None:
                updates["heartbeat_at"] = heartbeat_at
            updated = current.model_copy(update=updates)
            self._jobs[job_id] = updated
            return updated

    def list_queued(self, *, source_id: Id | None = None) -> list[JobEntry]:
        with self._lock:
            items = [
                j
                for j in self._jobs.values()
                if j.status == JobStatus.QUEUED and (source_id is None or j.source_id == source_id)
            ]
            return sorted(items, key=lambda j: j.job_id)

    def list_stale_running(self, *, cutoff: datetime) -> list[JobEntry]:
        with self._lock:
            stale: list[JobEntry] = []
            for j in self._jobs.values():
                if j.status != JobStatus.RUNNING:
                    continue
                ref_time = j.heartbeat_at or j.started_at
                if ref_time is not None and _as_utc(ref_time) < _as_utc(cutoff):
                    stale.append(j)
            return stale


class SqlJobRepository:
    """SQLAlchemy-backed JobRepository for PostgreSQL and SQLite."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    def create(self, entry: JobEntry) -> tuple[JobEntry, bool]:
        if entry.idempotency_key is not None:
            existing = self.get_by_idempotency_key(entry.idempotency_key)
            if existing is not None:
                return existing, False

        record = _entry_to_record(entry)
        try:
            with session_scope(self._factory) as session:
                session.add(record)
            return entry, True
        except IntegrityError:
            if entry.idempotency_key is not None:
                existing = self.get_by_idempotency_key(entry.idempotency_key)
                if existing is not None:
                    return existing, False
            raise

    def get(self, job_id: Id) -> JobEntry:
        with session_scope(self._factory) as session:
            record = session.get(JobRecord, job_id)
            if record is None:
                raise not_found("job", job_id)
            return _record_to_entry(record)

    def get_by_idempotency_key(self, key: str) -> JobEntry | None:
        with session_scope(self._factory) as session:
            stmt = select(JobRecord).where(JobRecord.idempotency_key == key)
            record = session.scalar(stmt)
            return _record_to_entry(record) if record is not None else None

    def update(self, job_id: Id, **changes: Any) -> JobEntry:
        with session_scope(self._factory) as session:
            record = session.get(JobRecord, job_id)
            if record is None:
                raise not_found("job", job_id)
            if "progress_pct" in changes:
                changes["progress_pct"] = clamp_monotonic_progress(
                    record.progress_pct, changes["progress_pct"]
                )
            for field, val in changes.items():
                if field == "payload":
                    record.payload_json = val
                elif field == "pipeline_state":
                    record.pipeline_state_json = (
                        val.model_dump(mode="json") if isinstance(val, PipelineState) else val
                    )
                elif field == "status" and isinstance(val, JobStatus):
                    record.status = val.value
                else:
                    setattr(record, field, val)
            session.flush()
            return _record_to_entry(record)

    def update_progress(
        self,
        job_id: Id,
        pct: float,
        message: str = "",
        *,
        heartbeat_at: datetime | None = None,
    ) -> JobEntry:
        with session_scope(self._factory) as session:
            record = session.get(JobRecord, job_id)
            if record is None:
                raise not_found("job", job_id)
            record.progress_pct = clamp_monotonic_progress(record.progress_pct, pct)
            if message:
                record.message = message
            if heartbeat_at is not None:
                record.heartbeat_at = heartbeat_at
            session.flush()
            return _record_to_entry(record)

    def list_queued(self, *, source_id: Id | None = None) -> list[JobEntry]:
        with session_scope(self._factory) as session:
            stmt = select(JobRecord).where(JobRecord.status == JobStatus.QUEUED.value)
            if source_id is not None:
                stmt = stmt.where(JobRecord.source_id == source_id)
            stmt = stmt.order_by(JobRecord.job_id)
            return [_record_to_entry(r) for r in session.scalars(stmt)]

    def list_stale_running(self, *, cutoff: datetime) -> list[JobEntry]:
        with session_scope(self._factory) as session:
            stmt = select(JobRecord).where(JobRecord.status == JobStatus.RUNNING.value)
            rows = list(session.scalars(stmt))
            stale: list[JobEntry] = []
            for r in rows:
                ref_time = r.heartbeat_at or r.started_at
                if ref_time is not None and _as_utc(ref_time) < _as_utc(cutoff):
                    stale.append(_record_to_entry(r))
            return stale


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _entry_to_record(entry: JobEntry) -> JobRecord:
    return JobRecord(
        job_id=entry.job_id,
        workspace_id=entry.workspace_id,
        kind=entry.kind,
        status=entry.status.value,
        payload_json=dict(entry.payload),
        source_id=entry.source_id,
        idempotency_key=entry.idempotency_key,
        progress_pct=entry.progress_pct,
        message=entry.message,
        current_step=entry.current_step,
        total_steps=entry.total_steps,
        error_code=entry.error_code,
        error_message=entry.error_message,
        result_ref=entry.result_ref,
        cancel_requested=entry.cancel_requested,
        attempts=entry.attempts,
        soft_timeout_s=entry.soft_timeout_s,
        hard_timeout_s=entry.hard_timeout_s,
        started_at=entry.started_at,
        finished_at=entry.finished_at,
        heartbeat_at=entry.heartbeat_at,
        pipeline_state_json=(
            entry.pipeline_state.model_dump(mode="json") if entry.pipeline_state else None
        ),
    )


def _record_to_entry(record: JobRecord) -> JobEntry:
    pipeline = (
        PipelineState.model_validate(record.pipeline_state_json)
        if record.pipeline_state_json is not None
        else None
    )
    return JobEntry(
        job_id=record.job_id,
        workspace_id=record.workspace_id,
        kind=record.kind,
        status=JobStatus(record.status),
        payload=dict(record.payload_json or {}),
        source_id=record.source_id,
        idempotency_key=record.idempotency_key,
        progress_pct=record.progress_pct,
        message=record.message,
        current_step=record.current_step,
        total_steps=record.total_steps,
        error_code=record.error_code,
        error_message=record.error_message,
        result_ref=record.result_ref,
        cancel_requested=record.cancel_requested,
        attempts=record.attempts,
        soft_timeout_s=record.soft_timeout_s,
        hard_timeout_s=record.hard_timeout_s,
        started_at=_as_utc(record.started_at) if record.started_at else None,
        finished_at=_as_utc(record.finished_at) if record.finished_at else None,
        heartbeat_at=_as_utc(record.heartbeat_at) if record.heartbeat_at else None,
        pipeline_state=pipeline,
    )


def compute_stale_cutoff(now: datetime, stale_after_s: float) -> datetime:
    """Return the UTC cutoff timestamp for stale running job detection."""
    return _as_utc(now) - timedelta(seconds=stale_after_s)
