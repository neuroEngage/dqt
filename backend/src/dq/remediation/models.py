"""SQLAlchemy ORM models for the remediation module."""

from __future__ import annotations

from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from dq.platform.db import Base, TimestampMixin


class DatasetVersionRow(Base, TimestampMixin):
    """Immutable dataset version with cumulative recipe and optimistic head tracking."""

    __tablename__ = "dataset_versions"
    __table_args__ = (
        UniqueConstraint("dataset_id", "version_num", name="uq_dataset_versions_num"),
    )

    version_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    parent_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    version_num: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(32), nullable=False)
    source_id: Mapped[str] = mapped_column(String(36), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    row_key: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="development")
    recipe_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    recipe_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    is_head: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, index=True)
    created_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class FixPlanRow(Base, TimestampMixin):
    """Persistent FixPlan state machine record."""

    __tablename__ = "fix_plans"

    plan_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    base_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    issue_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    recipe_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    recipe_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    state: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    requested_by: Mapped[str] = mapped_column(String(36), nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(36), nullable=True)
    result_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True)


class FixApprovalRow(Base, TimestampMixin):
    """Immutable approval/rejection decision log for a FixPlan."""

    __tablename__ = "fix_approvals"

    approval_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    plan_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("fix_plans.plan_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    workspace_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    actor_id: Mapped[str] = mapped_column(String(36), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)  # approved / rejected
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
