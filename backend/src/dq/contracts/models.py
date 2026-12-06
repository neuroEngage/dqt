"""Shared data transfer objects. Immutable, JSON-serialisable, no behaviour."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, computed_field

from dq.contracts.enums import (
    CheckStatus,
    Dimension,
    Environment,
    FixState,
    IssueStatus,
    JobStatus,
    PredicateOp,
    Role,
    SemanticType,
    Severity,
    SourceKind,
)

Id = str
T = TypeVar("T")


class DTO(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Page(DTO, Generic[T]):
    items: list[T]
    total: int
    offset: int
    limit: int


# ----------------------------------------------------------------- identity
class Principal(DTO):
    user_id: Id
    email: str
    workspace_id: Id | None = None
    roles: list[Role] = Field(default_factory=list)  # roles in workspace_id
    is_admin: bool = False


class AuditEvent(DTO):
    event_id: Id
    at: datetime
    actor_id: Id | None
    workspace_id: Id | None
    action: str  # e.g. "fix.approved"
    target_type: str
    target_id: Id | None = None
    detail: dict[str, Any] = Field(default_factory=dict)  # never secrets or raw PII
    prev_hash: str | None = None
    hash: str | None = None


# ------------------------------------------------------------------ sources
class ConnectionTestResult(DTO):
    ok: bool
    server_version: str | None = None
    latency_ms: int | None = None
    ssl_in_use: bool | None = None
    has_write_privileges: bool | None = None  # warn or block when True
    error_code: str | None = None
    error_message: str | None = None


class ColumnInfo(DTO):
    name: str
    data_type: str
    nullable: bool = True
    is_pk: bool = False
    is_unique: bool = False
    is_fk: bool = False
    references: str | None = None  # "schema.table.column"


class TableInfo(DTO):
    schema_name: str
    name: str
    row_estimate: int | None = None
    size_bytes: int | None = None
    column_count: int | None = None


class Relationship(DTO):
    from_table: str  # "schema.table"
    from_columns: list[str]
    to_table: str
    to_columns: list[str]
    inferred: bool = False  # True when guessed from names, not a declared FK


# ---------------------------------------------------------- recipes / refs
class RecipeStep(DTO):
    step_id: Id
    fix_type: str  # registered FixHandler.fix_type
    column: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)  # fully resolved constants


class Recipe(DTO):
    """Ordered, deterministic list of fixes. Same steps => same hash => same output."""

    steps: list[RecipeStep] = Field(default_factory=list)
    recipe_hash: str = ""


class DatasetRef(DTO):
    """Addresses one version of one dataset.

    FILE: ``relation`` is a Parquet path. POSTGRESQL: ``relation`` is "schema.table",
    and a non-empty ``recipe`` makes this a *virtual* version (base table + recipe
    compiled to SQL), so nothing is ever copied out of a large source.
    """

    dataset_id: Id
    version_id: Id
    source_id: Id
    kind: SourceKind
    relation: str
    recipe: Recipe | None = None
    row_key: list[str] = Field(default_factory=list)
    environment: Environment = Environment.DEVELOPMENT


# ---------------------------------------------------------------- profiling
class SamplingPolicy(DTO):
    max_exact_rows: int = 5_000_000
    target_sample_rows: int = 1_000_000
    seed: int = 42


class ValueCount(DTO):
    value: str | None
    count: int


class HistogramBin(DTO):
    lower: float | None = None
    upper: float | None = None
    label: str | None = None  # categorical or date bucket
    count: int = 0


class ColumnProfile(DTO):
    name: str
    data_type: str
    semantic_type: SemanticType = SemanticType.UNKNOWN
    semantic_confidence: float = 0.0
    row_count: int = 0
    null_count: int = 0
    blank_count: int = 0
    placeholder_count: int = 0  # N/A, NA, None, Unknown, -, ?
    distinct_count: int | None = None
    distinct_is_estimated: bool = False
    min: float | str | None = None
    max: float | str | None = None
    mean: float | None = None
    median: float | None = None
    std: float | None = None
    p25: float | None = None
    p75: float | None = None
    p95: float | None = None
    skewness: float | None = None
    min_length: int | None = None
    max_length: int | None = None
    top_values: list[ValueCount] = Field(default_factory=list)
    histogram: list[HistogramBin] = Field(default_factory=list)
    text_looks_numeric: bool = False  # numbers stored as text
    text_looks_date: bool = False  # dates stored as text
    error: str | None = None  # column-level failure never fails the whole run

    @computed_field  # type: ignore[prop-decorator]
    @property
    def null_pct(self) -> float:
        return 0.0 if self.row_count == 0 else 100.0 * self.null_count / self.row_count


class TableProfile(DTO):
    dataset_id: Id
    version_id: Id
    row_count: int
    is_estimated: bool = False
    sample_pct: float | None = None
    columns: list[ColumnProfile]
    duration_s: float = 0.0
    created_at: datetime | None = None


# ----------------------------------------------------------------- quality
class Predicate(DTO):
    """Rule AST: describes a VALID row. Violations are rows where it is false."""

    op: PredicateOp
    column: str | None = None
    args: dict[str, Any] = Field(default_factory=dict)
    children: list[Predicate] = Field(default_factory=list)


Predicate.model_rebuild()


class RuleSpec(DTO):
    rule_id: Id
    rule_code: str  # e.g. EMAIL_FORMAT_02, shown in the Investigate screen
    name: str
    dimension: Dimension
    columns: list[str]
    predicate: Predicate
    severity: Severity = Severity.MEDIUM
    warn_pct: float = 0.1  # percent of checked rows
    fail_pct: float = 1.0  # 0 means any violation fails
    enabled: bool = True
    builtin: bool = True
    description: str = ""


class RuleResult(DTO):
    rule_id: Id
    status: CheckStatus
    checked_rows: int
    violations: int
    violation_pct: float
    is_estimated: bool = False
    failing_keys_sample: list[dict[str, Any]] = Field(default_factory=list)
    error: str | None = None


class ScoreContribution(DTO):
    rule_id: Id
    weight: float
    pass_rate: float


class DimensionScore(DTO):
    dimension: Dimension
    score: float  # 0..100
    rules_evaluated: int
    contributions: list[ScoreContribution] = Field(default_factory=list)


class QualityScore(DTO):
    overall: float
    label: str  # Healthy / Needs attention / At risk
    dimensions: list[DimensionScore]


class Assessment(DTO):
    assessment_id: Id
    dataset_id: Id
    version_id: Id
    results: list[RuleResult]
    score: QualityScore
    created_at: datetime | None = None


class Issue(DTO):
    issue_id: Id
    assessment_id: Id
    rule_id: Id
    rule_code: str
    column: str | None
    severity: Severity
    status: IssueStatus = IssueStatus.OPEN
    affected_rows: int
    summary: str


class AffectedRow(DTO):
    key: dict[str, Any]
    values: dict[str, Any]
    flag_reason: str  # human 'why flagged', e.g. "Missing @"


# -------------------------------------------------------------- remediation
class BeforeAfterRow(DTO):
    key: dict[str, Any]
    before: Any
    after: Any


class FixPreview(DTO):
    affected_rows: int
    unresolved_nulls: int = 0
    sample: list[BeforeAfterRow] = Field(default_factory=list)
    next_version_label: str = ""


class FixPlan(DTO):
    plan_id: Id
    dataset_id: Id
    base_version_id: Id
    issue_id: Id | None = None
    recipe: Recipe
    state: FixState = FixState.DRAFT
    reason: str = ""
    requested_by: Id
    approved_by: Id | None = None
    result_version_id: Id | None = None


# ----------------------------------------------------------------- insights
class VersionSnapshot(DTO):
    version_id: Id
    parent_version_id: Id | None = None
    label: str  # v12
    recipe_hash: str = ""
    metrics: dict[str, float] = Field(default_factory=dict)  # stable metric keys
    histograms: dict[str, list[HistogramBin]] = Field(default_factory=dict)
    quality: QualityScore | None = None
    captured_at: datetime | None = None


class MetricDelta(DTO):
    metric: str
    baseline: float | None
    current: float | None
    delta: float | None
    unit: str = ""  # "", "pp", "rows"
    improved: bool | None = None  # None means no change or not comparable


class ComparisonResult(DTO):
    baseline_version_id: Id
    current_version_id: Id
    deltas: list[MetricDelta]


# --------------------------------------------------------------------- jobs
class JobInfo(DTO):
    job_id: Id
    kind: str
    status: JobStatus
    progress_pct: float = 0.0
    message: str = ""
    current_step: int = 0
    total_steps: int = 0
    error_code: str | None = None
    result_ref: str | None = None


__all__ = [n for n in dir() if n[0].isupper() or n == "Id"]
