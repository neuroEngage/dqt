"""Ports (interfaces) between modules. Modules depend on these, never on each other."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

import polars as pl

from dq.contracts.enums import Environment, Permission
from dq.contracts.models import (
    AffectedRow,
    AuditEvent,
    ColumnInfo,
    ColumnProfile,
    ConnectionTestResult,
    DatasetRef,
    FixPreview,
    Id,
    JobInfo,
    Page,
    Principal,
    RecipeStep,
    Relationship,
    RuleResult,
    RuleSpec,
    SamplingPolicy,
    TableInfo,
    TableProfile,
)

if TYPE_CHECKING:  # sqlglot is only needed for typing here
    from sqlglot import exp


@runtime_checkable
class Clock(Protocol):
    def now(self) -> datetime: ...


@runtime_checkable
class SecretVault(Protocol):
    def encrypt(self, plaintext: str) -> str: ...
    def decrypt(self, token: str) -> str: ...


@runtime_checkable
class Authorizer(Protocol):
    def require(
        self,
        principal: Principal,
        permission: Permission,
        *,
        environment: Environment | None = None,
    ) -> None:
        """Raise AppError(FORBIDDEN) when the principal lacks the permission."""

    def require_distinct_actor(self, maker_id: Id, checker_id: Id) -> None:
        """Raise AppError(MAKER_CHECKER_VIOLATION) when maker == checker."""


@runtime_checkable
class AuditLog(Protocol):
    def record(self, event: AuditEvent) -> AuditEvent: ...
    def verify_chain(self) -> bool: ...


@runtime_checkable
class ProgressReporter(Protocol):
    """Passed into every long operation. Check ``cancelled()`` between units of work."""

    def report(self, pct: float, message: str = "") -> None: ...
    def cancelled(self) -> bool: ...


@runtime_checkable
class JobRunner(Protocol):
    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        source_id: Id | None = None,
        idempotency_key: str | None = None,
    ) -> Id: ...
    def get(self, job_id: Id) -> JobInfo: ...
    def cancel(self, job_id: Id) -> None: ...


@runtime_checkable
class SourceConnector(Protocol):
    def test(self) -> ConnectionTestResult: ...
    def list_schemas(self) -> list[str]: ...
    def list_tables(
        self,
        *,
        schema: str | None,
        search: str | None,
        sort: str,
        offset: int,
        limit: int,
    ) -> Page[TableInfo]: ...
    def columns(self, schema: str, table: str) -> list[ColumnInfo]: ...
    def relationships(self, schema: str | None = None) -> list[Relationship]: ...
    def run_readonly(
        self,
        sql: str,
        params: dict[str, Any] | None = None,
        *,
        limit: int,
        timeout_s: int,
        trusted: bool = False,
    ) -> pl.DataFrame:
        """``trusted=False`` forces SQLGuard (user SQL). ``trusted=True`` is for
        system-generated statements only and still runs in a read-only session."""

    def close(self) -> None: ...


@runtime_checkable
class DatasetReader(Protocol):
    def scan(self, ref: DatasetRef) -> pl.LazyFrame:
        """FILE datasets only (applies the recipe lazily)."""

    def sample(
        self,
        ref: DatasetRef,
        columns: list[str] | None,
        limit: int,
        seed: int,
    ) -> pl.DataFrame:
        """Works for both kinds. PostgreSQL uses TABLESAMPLE plus recipe SQL."""


@runtime_checkable
class ProfileEngine(Protocol):
    def profile(
        self,
        ref: DatasetRef,
        *,
        columns: list[str] | None,
        sampling: SamplingPolicy,
        progress: ProgressReporter,
    ) -> TableProfile: ...


@runtime_checkable
class RuleCatalogue(Protocol):
    def rules_for(
        self,
        profile: TableProfile,
        relationships: list[Relationship],
    ) -> list[RuleSpec]: ...


@runtime_checkable
class PredicateEngine(Protocol):
    """One implementation per backend (Polars, PostgreSQL). Both must agree."""

    def evaluate(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        key_sample: int,
        accepted_values: set[str] | None = None,
    ) -> RuleResult: ...
    def affected_rows(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        offset: int,
        limit: int,
    ) -> Page[AffectedRow]: ...


@runtime_checkable
class FixHandler(Protocol):
    fix_type: str

    def applicable(self, column: ColumnProfile) -> bool: ...
    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        """Suggested options with a reason (e.g. median when |skew| > 1)."""

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        """Freeze computed constants (median, mode...) into params for reproducibility."""

    def apply(self, frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame: ...
    def to_select(
        self,
        step: RecipeStep,
        relation: exp.Expression,
        columns: list[str],
    ) -> exp.Select:
        """Same transform as SQL, so large PostgreSQL tables are never copied."""

    def preview(
        self,
        frame: pl.DataFrame,
        step: RecipeStep,
        *,
        key: list[str],
        limit: int,
    ) -> FixPreview: ...
