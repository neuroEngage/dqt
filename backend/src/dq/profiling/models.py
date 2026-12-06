"""SQLAlchemy ORM models for the profiling module."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dq.platform.db import Base, TimestampMixin


class ProfileRunORM(Base, TimestampMixin):
    """Persisted metadata and summary for a single profiling run."""

    __tablename__ = "profile_runs"

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    cache_key: Mapped[str] = mapped_column(String(140), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="succeeded")
    row_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    sample_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    is_stale_source: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    has_partial_errors: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    delta_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    columns: Mapped[list[ColumnProfileORM]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="ColumnProfileORM.ordinal",
    )


class ColumnProfileORM(Base, TimestampMixin):
    """Persisted column-level profile belonging to a ``ProfileRunORM``."""

    __tablename__ = "column_profiles"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("profile_runs.run_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    run: Mapped[ProfileRunORM] = relationship(back_populates="columns")


__all__ = ["ColumnProfileORM", "ProfileRunORM"]
