"""SQLAlchemy ORM models for the insights module."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from dq.platform.db import Base, TimestampMixin


class VersionSnapshotRow(Base, TimestampMixin):
    """Immutable snapshot captured once per dataset version."""

    __tablename__ = "insights_version_snapshots"

    version_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    parent_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    recipe_hash: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SavedMetricRow(Base, TimestampMixin):
    """User-defined SQL metric evaluated against a dataset version's relation."""

    __tablename__ = "insights_saved_metrics"
    __table_args__ = (
        UniqueConstraint("workspace_id", "dataset_id", "name", name="uq_saved_metric_name"),
    )

    metric_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sql: Mapped[str] = mapped_column(Text, nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    direction: Mapped[str] = mapped_column(String(32), nullable=False, default="neutral")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ReportRow(Base, TimestampMixin):
    """Persisted deterministic report model."""

    __tablename__ = "insights_reports"

    report_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    baseline_version_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    report_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
