"""Repository port, SQLAlchemy adapter, and in-memory adapter for insights."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.models import Id, VersionSnapshot
from dq.insights.domain.types import MetricDirection, ReportModel, SavedMetricSpec
from dq.insights.models import ReportRow, SavedMetricRow, VersionSnapshotRow
from dq.platform.errors import conflict


@dataclass(frozen=True)
class StoredSnapshot:
    """Snapshot paired with its workspace and dataset ownership metadata."""

    workspace_id: Id
    dataset_id: Id
    snapshot: VersionSnapshot


@runtime_checkable
class InsightsRepo(Protocol):
    """Persistence port for snapshots, saved metrics, and reports."""

    def save_snapshot(self, stored: StoredSnapshot) -> StoredSnapshot: ...
    def get_snapshot(self, workspace_id: Id, version_id: Id) -> StoredSnapshot | None: ...
    def list_snapshots(self, workspace_id: Id, dataset_id: Id) -> list[StoredSnapshot]: ...

    def create_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec: ...
    def get_metric(self, workspace_id: Id, metric_id: Id) -> SavedMetricSpec | None: ...
    def list_metrics(self, workspace_id: Id, dataset_id: Id) -> list[SavedMetricSpec]: ...
    def update_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec: ...
    def delete_metric(self, workspace_id: Id, metric_id: Id) -> bool: ...

    def save_report(self, report: ReportModel) -> ReportModel: ...
    def get_report(self, workspace_id: Id, report_id: Id) -> ReportModel | None: ...


class InMemoryInsightsRepo:
    """In-memory repository for unit tests and local development."""

    def __init__(self) -> None:
        self._snapshots: dict[Id, StoredSnapshot] = {}
        self._metrics: dict[Id, SavedMetricSpec] = {}
        self._reports: dict[Id, ReportModel] = {}

    def save_snapshot(self, stored: StoredSnapshot) -> StoredSnapshot:
        if stored.snapshot.version_id in self._snapshots:
            raise conflict(
                f"Snapshot already exists for version {stored.snapshot.version_id}",
                {"version_id": stored.snapshot.version_id},
            )
        self._snapshots[stored.snapshot.version_id] = stored
        return stored

    def get_snapshot(self, workspace_id: Id, version_id: Id) -> StoredSnapshot | None:
        item = self._snapshots.get(version_id)
        if item is None or item.workspace_id != workspace_id:
            return None
        return item

    def list_snapshots(self, workspace_id: Id, dataset_id: Id) -> list[StoredSnapshot]:
        items = [
            s
            for s in self._snapshots.values()
            if s.workspace_id == workspace_id and s.dataset_id == dataset_id
        ]
        return sorted(items, key=lambda s: s.snapshot.version_id)

    def create_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec:
        for existing in self._metrics.values():
            if (
                existing.workspace_id == metric.workspace_id
                and existing.dataset_id == metric.dataset_id
                and existing.name == metric.name
            ):
                raise conflict(
                    f"Saved metric '{metric.name}' already exists for dataset {metric.dataset_id}",
                    {"name": metric.name, "dataset_id": metric.dataset_id},
                )
        self._metrics[metric.metric_id] = metric
        return metric

    def get_metric(self, workspace_id: Id, metric_id: Id) -> SavedMetricSpec | None:
        item = self._metrics.get(metric_id)
        if item is None or item.workspace_id != workspace_id:
            return None
        return item

    def list_metrics(self, workspace_id: Id, dataset_id: Id) -> list[SavedMetricSpec]:
        items = [
            m
            for m in self._metrics.values()
            if m.workspace_id == workspace_id and m.dataset_id == dataset_id
        ]
        return sorted(items, key=lambda m: m.name)

    def update_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec:
        for existing in self._metrics.values():
            if (
                existing.metric_id != metric.metric_id
                and existing.workspace_id == metric.workspace_id
                and existing.dataset_id == metric.dataset_id
                and existing.name == metric.name
            ):
                raise conflict(
                    f"Saved metric '{metric.name}' already exists for dataset {metric.dataset_id}",
                    {"name": metric.name, "dataset_id": metric.dataset_id},
                )
        self._metrics[metric.metric_id] = metric
        return metric

    def delete_metric(self, workspace_id: Id, metric_id: Id) -> bool:
        item = self._metrics.get(metric_id)
        if item is None or item.workspace_id != workspace_id:
            return False
        del self._metrics[metric_id]
        return True

    def save_report(self, report: ReportModel) -> ReportModel:
        self._reports[report.report_id] = report
        return report

    def get_report(self, workspace_id: Id, report_id: Id) -> ReportModel | None:
        item = self._reports.get(report_id)
        if item is None or item.workspace_id != workspace_id:
            return None
        return item


class SqlAlchemyInsightsRepo:
    """SQLAlchemy-backed repository for insights persistence."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    def save_snapshot(self, stored: StoredSnapshot) -> StoredSnapshot:
        snap = stored.snapshot
        with self._factory() as session:
            existing = session.get(VersionSnapshotRow, snap.version_id)
            if existing is not None:
                raise conflict(
                    f"Snapshot already exists for version {snap.version_id}",
                    {"version_id": snap.version_id},
                )
            if snap.captured_at is None:
                raise RuntimeError("Snapshot captured_at must be set before persistence")
            row = VersionSnapshotRow(
                version_id=snap.version_id,
                workspace_id=stored.workspace_id,
                dataset_id=stored.dataset_id,
                parent_version_id=snap.parent_version_id,
                label=snap.label,
                recipe_hash=snap.recipe_hash,
                snapshot_json=snap.model_dump(mode="json"),
                captured_at=snap.captured_at,
            )
            session.add(row)
            session.commit()
        return stored

    def get_snapshot(self, workspace_id: Id, version_id: Id) -> StoredSnapshot | None:
        with self._factory() as session:
            stmt = select(VersionSnapshotRow).where(
                VersionSnapshotRow.version_id == version_id,
                VersionSnapshotRow.workspace_id == workspace_id,
            )
            row = session.scalar(stmt)
            if row is None:
                return None
            return StoredSnapshot(
                workspace_id=row.workspace_id,
                dataset_id=row.dataset_id,
                snapshot=VersionSnapshot.model_validate(row.snapshot_json),
            )

    def list_snapshots(self, workspace_id: Id, dataset_id: Id) -> list[StoredSnapshot]:
        with self._factory() as session:
            stmt = (
                select(VersionSnapshotRow)
                .where(
                    VersionSnapshotRow.workspace_id == workspace_id,
                    VersionSnapshotRow.dataset_id == dataset_id,
                )
                .order_by(VersionSnapshotRow.version_id)
            )
            rows = session.scalars(stmt).all()
            return [
                StoredSnapshot(
                    workspace_id=r.workspace_id,
                    dataset_id=r.dataset_id,
                    snapshot=VersionSnapshot.model_validate(r.snapshot_json),
                )
                for r in rows
            ]

    def create_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec:
        with self._factory() as session:
            dup = session.scalar(
                select(SavedMetricRow).where(
                    SavedMetricRow.workspace_id == metric.workspace_id,
                    SavedMetricRow.dataset_id == metric.dataset_id,
                    SavedMetricRow.name == metric.name,
                )
            )
            if dup is not None:
                raise conflict(
                    f"Saved metric '{metric.name}' already exists for dataset {metric.dataset_id}",
                    {"name": metric.name, "dataset_id": metric.dataset_id},
                )
            row = SavedMetricRow(
                metric_id=metric.metric_id,
                workspace_id=metric.workspace_id,
                dataset_id=metric.dataset_id,
                name=metric.name,
                sql=metric.sql,
                unit=metric.unit,
                direction=metric.direction.value,
                description=metric.description,
            )
            session.add(row)
            session.commit()
        return metric

    def get_metric(self, workspace_id: Id, metric_id: Id) -> SavedMetricSpec | None:
        with self._factory() as session:
            row = session.scalar(
                select(SavedMetricRow).where(
                    SavedMetricRow.metric_id == metric_id,
                    SavedMetricRow.workspace_id == workspace_id,
                )
            )
            if row is None:
                return None
            return self._to_metric_spec(row)

    def list_metrics(self, workspace_id: Id, dataset_id: Id) -> list[SavedMetricSpec]:
        with self._factory() as session:
            rows = session.scalars(
                select(SavedMetricRow)
                .where(
                    SavedMetricRow.workspace_id == workspace_id,
                    SavedMetricRow.dataset_id == dataset_id,
                )
                .order_by(SavedMetricRow.name)
            ).all()
            return [self._to_metric_spec(r) for r in rows]

    def update_metric(self, metric: SavedMetricSpec) -> SavedMetricSpec:
        with self._factory() as session:
            dup = session.scalar(
                select(SavedMetricRow).where(
                    SavedMetricRow.metric_id != metric.metric_id,
                    SavedMetricRow.workspace_id == metric.workspace_id,
                    SavedMetricRow.dataset_id == metric.dataset_id,
                    SavedMetricRow.name == metric.name,
                )
            )
            if dup is not None:
                raise conflict(
                    f"Saved metric '{metric.name}' already exists for dataset {metric.dataset_id}",
                    {"name": metric.name, "dataset_id": metric.dataset_id},
                )
            row = session.get(SavedMetricRow, metric.metric_id)
            if row is not None:
                row.name = metric.name
                row.sql = metric.sql
                row.unit = metric.unit
                row.direction = metric.direction.value
                row.description = metric.description
                session.commit()
        return metric

    def delete_metric(self, workspace_id: Id, metric_id: Id) -> bool:
        with self._factory() as session:
            row = session.scalar(
                select(SavedMetricRow).where(
                    SavedMetricRow.metric_id == metric_id,
                    SavedMetricRow.workspace_id == workspace_id,
                )
            )
            if row is None:
                return False
            session.delete(row)
            session.commit()
            return True

    def save_report(self, report: ReportModel) -> ReportModel:
        with self._factory() as session:
            row = ReportRow(
                report_id=report.report_id,
                workspace_id=report.workspace_id,
                dataset_id=report.dataset_id,
                version_id=report.version_id,
                baseline_version_id=report.baseline_version_id,
                content_hash=report.content_hash,
                report_json=report.model_dump(mode="json"),
            )
            session.add(row)
            session.commit()
        return report

    def get_report(self, workspace_id: Id, report_id: Id) -> ReportModel | None:
        with self._factory() as session:
            row = session.scalar(
                select(ReportRow).where(
                    ReportRow.report_id == report_id,
                    ReportRow.workspace_id == workspace_id,
                )
            )
            if row is None:
                return None
            return ReportModel.model_validate(row.report_json)

    @staticmethod
    def _to_metric_spec(row: SavedMetricRow) -> SavedMetricSpec:
        return SavedMetricSpec(
            metric_id=row.metric_id,
            workspace_id=row.workspace_id,
            dataset_id=row.dataset_id,
            name=row.name,
            sql=row.sql,
            unit=row.unit,
            direction=MetricDirection(row.direction),
            description=row.description,
        )
