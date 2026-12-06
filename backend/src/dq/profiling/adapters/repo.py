"""Repository port and adapters (SQLAlchemy + in-memory) for profiling runs."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.models import DTO, ColumnProfile, Id, TableProfile
from dq.platform.db import session_scope
from dq.platform.ids import new_id
from dq.profiling.domain.stats import ProfileDelta
from dq.profiling.models import ColumnProfileORM, ProfileRunORM


class ProfileRunRecord(DTO):
    """Stored profiling run with metadata, deltas, and full TableProfile."""

    run_id: Id
    workspace_id: Id
    dataset_id: Id
    version_id: Id
    config_hash: str
    cache_key: str
    profile: TableProfile
    delta: ProfileDelta | None = None
    is_stale_source: bool = False
    has_partial_errors: bool = False


@runtime_checkable
class ProfileRepository(Protocol):
    """Persistence interface for profiling runs."""

    def save_run(self, record: ProfileRunRecord) -> ProfileRunRecord: ...
    def get_run(self, workspace_id: Id, run_id: Id) -> ProfileRunRecord | None: ...
    def get_latest_run(
        self, workspace_id: Id, dataset_id: Id, *, version_id: Id | None = None
    ) -> ProfileRunRecord | None: ...
    def get_by_cache_key(self, workspace_id: Id, cache_key: str) -> ProfileRunRecord | None: ...
    def get_column(
        self, workspace_id: Id, run_id: Id, column_name: str
    ) -> ColumnProfile | None: ...


class InMemoryProfileRepository:
    """In-memory ProfileRepository for unit tests and fakes."""

    def __init__(self) -> None:
        self._runs: dict[Id, ProfileRunRecord] = {}
        self._order: list[Id] = []

    def save_run(self, record: ProfileRunRecord) -> ProfileRunRecord:
        self._runs[record.run_id] = record
        if record.run_id not in self._order:
            self._order.append(record.run_id)
        return record

    def get_run(self, workspace_id: Id, run_id: Id) -> ProfileRunRecord | None:
        rec = self._runs.get(run_id)
        if rec is None or rec.workspace_id != workspace_id:
            return None
        return rec

    def get_latest_run(
        self, workspace_id: Id, dataset_id: Id, *, version_id: Id | None = None
    ) -> ProfileRunRecord | None:
        for rid in reversed(self._order):
            rec = self._runs[rid]
            if rec.workspace_id != workspace_id or rec.dataset_id != dataset_id:
                continue
            if version_id is not None and rec.version_id != version_id:
                continue
            return rec
        return None

    def get_by_cache_key(self, workspace_id: Id, cache_key: str) -> ProfileRunRecord | None:
        for rid in reversed(self._order):
            rec = self._runs[rid]
            if rec.workspace_id == workspace_id and rec.cache_key == cache_key:
                return rec
        return None

    def get_column(self, workspace_id: Id, run_id: Id, column_name: str) -> ColumnProfile | None:
        rec = self.get_run(workspace_id, run_id)
        if rec is None:
            return None
        for col in rec.profile.columns:
            if col.name == column_name:
                return col
        return None


class SqlAlchemyProfileRepository:
    """SQLAlchemy-backed ProfileRepository."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    def save_run(self, record: ProfileRunRecord) -> ProfileRunRecord:
        with session_scope(self._factory) as session:
            orm_run = ProfileRunORM(
                run_id=record.run_id,
                workspace_id=record.workspace_id,
                dataset_id=record.dataset_id,
                version_id=record.version_id,
                config_hash=record.config_hash,
                cache_key=record.cache_key,
                status="partial" if record.has_partial_errors else "succeeded",
                row_count=record.profile.row_count,
                is_estimated=record.profile.is_estimated,
                sample_pct=record.profile.sample_pct,
                duration_s=record.profile.duration_s,
                is_stale_source=record.is_stale_source,
                has_partial_errors=record.has_partial_errors,
                delta_json=(
                    record.delta.model_dump(mode="json") if record.delta is not None else None
                ),
                completed_at=record.profile.created_at,
                columns=[
                    ColumnProfileORM(
                        id=new_id(),
                        run_id=record.run_id,
                        ordinal=idx,
                        name=col.name,
                        payload_json=col.model_dump(mode="json", exclude={"null_pct"}),
                    )
                    for idx, col in enumerate(record.profile.columns)
                ],
            )
            session.add(orm_run)
        return record

    def get_run(self, workspace_id: Id, run_id: Id) -> ProfileRunRecord | None:
        with session_scope(self._factory) as session:
            stmt = select(ProfileRunORM).where(
                ProfileRunORM.workspace_id == workspace_id,
                ProfileRunORM.run_id == run_id,
            )
            row = session.scalar(stmt)
            return self._to_record(row) if row is not None else None

    def get_latest_run(
        self, workspace_id: Id, dataset_id: Id, *, version_id: Id | None = None
    ) -> ProfileRunRecord | None:
        with session_scope(self._factory) as session:
            stmt = select(ProfileRunORM).where(
                ProfileRunORM.workspace_id == workspace_id,
                ProfileRunORM.dataset_id == dataset_id,
            )
            if version_id is not None:
                stmt = stmt.where(ProfileRunORM.version_id == version_id)
            stmt = stmt.order_by(
                ProfileRunORM.created_at.desc(), ProfileRunORM.run_id.desc()
            ).limit(1)
            row = session.scalar(stmt)
            return self._to_record(row) if row is not None else None

    def get_by_cache_key(self, workspace_id: Id, cache_key: str) -> ProfileRunRecord | None:
        with session_scope(self._factory) as session:
            stmt = (
                select(ProfileRunORM)
                .where(
                    ProfileRunORM.workspace_id == workspace_id,
                    ProfileRunORM.cache_key == cache_key,
                )
                .order_by(ProfileRunORM.created_at.desc(), ProfileRunORM.run_id.desc())
                .limit(1)
            )
            row = session.scalar(stmt)
            return self._to_record(row) if row is not None else None

    def get_column(self, workspace_id: Id, run_id: Id, column_name: str) -> ColumnProfile | None:
        rec = self.get_run(workspace_id, run_id)
        if rec is None:
            return None
        for col in rec.profile.columns:
            if col.name == column_name:
                return col
        return None

    def _to_record(self, row: ProfileRunORM) -> ProfileRunRecord:
        cols = [ColumnProfile.model_validate(c.payload_json) for c in row.columns]
        profile = TableProfile(
            dataset_id=row.dataset_id,
            version_id=row.version_id,
            row_count=row.row_count,
            is_estimated=row.is_estimated,
            sample_pct=row.sample_pct,
            columns=cols,
            duration_s=row.duration_s,
            created_at=row.completed_at,
        )
        delta = ProfileDelta.model_validate(row.delta_json) if row.delta_json is not None else None
        return ProfileRunRecord(
            run_id=row.run_id,
            workspace_id=row.workspace_id,
            dataset_id=row.dataset_id,
            version_id=row.version_id,
            config_hash=row.config_hash,
            cache_key=row.cache_key,
            profile=profile,
            delta=delta,
            is_stale_source=row.is_stale_source,
            has_partial_errors=row.has_partial_errors,
        )


__all__ = [
    "InMemoryProfileRepository",
    "ProfileRepository",
    "ProfileRunRecord",
    "SqlAlchemyProfileRepository",
]
