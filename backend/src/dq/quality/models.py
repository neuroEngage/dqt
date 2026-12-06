"""SQLAlchemy ORM tables for the quality module (ARCHITECTURE.md section 9)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from dq.platform.db import Base, TimestampMixin


class RuleRecord(Base, TimestampMixin):
    """Persisted custom or built-in rule definition, versioned per workspace."""

    __tablename__ = "rules"
    __table_args__ = (UniqueConstraint("workspace_id", "rule_id", name="uq_rules_workspace_rule"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    dimension: Mapped[str] = mapped_column(String(32), nullable=False)
    columns_json: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    predicate_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    warn_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.1)
    fail_pct: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")


class AssessmentRecord(Base, TimestampMixin):
    """Persisted assessment run summary and quality score."""

    __tablename__ = "assessments"

    assessment_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    overall_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    score_label: Mapped[str] = mapped_column(String(64), nullable=False, default="Not assessed")
    score_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class RuleResultRecord(Base, TimestampMixin):
    """Individual rule evaluation result within an assessment."""

    __tablename__ = "rule_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    assessment_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("assessments.assessment_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    checked_rows: Mapped[int] = mapped_column(Integer, nullable=False)
    violations: Mapped[int] = mapped_column(Integer, nullable=False)
    violation_pct: Mapped[float] = mapped_column(Float, nullable=False)
    is_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failing_keys_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class IssueRecord(Base, TimestampMixin):
    """Derived issue with stable identity (workspace_id, dataset_id, rule_id, column)."""

    __tablename__ = "issues"
    __table_args__ = (
        Index("ix_issues_identity", "workspace_id", "dataset_id", "rule_id", "column"),
    )

    issue_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    assessment_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("assessments.assessment_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False)
    rule_code: Mapped[str] = mapped_column(String(64), nullable=False)
    column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    affected_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")


class IssueDispositionRecord(Base, TimestampMixin):
    """Audit trail of issue status dispositions by users."""

    __tablename__ = "issue_dispositions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    issue_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("issues.issue_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)


class AcceptedValueRecord(Base, TimestampMixin):
    """Values marked as valid by a user, keyed by rule/column/value hash."""

    __tablename__ = "accepted_values"
    __table_args__ = (
        UniqueConstraint(
            "workspace_id",
            "dataset_id",
            "rule_id",
            "column",
            "value_hash",
            name="uq_accepted_values_key",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workspace_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dataset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    rule_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    column: Mapped[str] = mapped_column(String(255), nullable=False)
    value_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_value: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False, default="")
    actor_id: Mapped[str] = mapped_column(String(64), nullable=False)
