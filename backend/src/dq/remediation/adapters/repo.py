"""Repository port, in-memory fake, and SQLAlchemy adapter for versions and fix plans."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.enums import Environment, FixState, SourceKind
from dq.contracts.models import DatasetRef, FixPlan, Id, Recipe
from dq.platform.db import session_scope
from dq.platform.errors import conflict, not_found
from dq.platform.ids import new_id
from dq.remediation.models import DatasetVersionRow, FixApprovalRow, FixPlanRow


class DatasetVersionRecord(BaseModel):
    """Immutable version metadata record."""

    model_config = ConfigDict(frozen=True)

    version_id: Id
    workspace_id: Id
    dataset_id: Id
    parent_version_id: Id | None = None
    version_num: int
    label: str
    source_id: Id
    kind: SourceKind
    relation: str
    row_key: list[str] = Field(default_factory=list)
    environment: Environment = Environment.DEVELOPMENT
    recipe: Recipe = Field(default_factory=Recipe)
    is_head: bool = True
    created_by: Id | None = None
    created_at: datetime | None = None

    def to_dataset_ref(self) -> DatasetRef:
        """Convert this version record into a ``DatasetRef``."""
        return DatasetRef(
            dataset_id=self.dataset_id,
            version_id=self.version_id,
            source_id=self.source_id,
            kind=self.kind,
            relation=self.relation,
            recipe=self.recipe if self.recipe.steps else None,
            row_key=list(self.row_key),
            environment=self.environment,
        )


@runtime_checkable
class RemediationRepository(Protocol):
    """Persistence port for dataset versions, fix plans, and approvals."""

    def create_initial_version(self, version: DatasetVersionRecord) -> DatasetVersionRecord: ...

    def get_version(
        self, workspace_id: Id, dataset_id: Id, version_id: Id
    ) -> DatasetVersionRecord | None: ...

    def get_head_version(self, workspace_id: Id, dataset_id: Id) -> DatasetVersionRecord | None: ...

    def list_versions(self, workspace_id: Id, dataset_id: Id) -> list[DatasetVersionRecord]: ...

    def append_version(
        self,
        workspace_id: Id,
        dataset_id: Id,
        *,
        expected_head_id: Id,
        new_version: DatasetVersionRecord,
    ) -> DatasetVersionRecord: ...

    def create_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan: ...

    def get_plan(self, workspace_id: Id, plan_id: Id) -> FixPlan | None: ...

    def update_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan: ...

    def list_plans(self, workspace_id: Id, dataset_id: Id) -> list[FixPlan]: ...

    def has_active_proposal(
        self,
        workspace_id: Id,
        dataset_id: Id,
        base_version_id: Id,
        *,
        exclude_plan_id: Id | None = None,
    ) -> bool: ...

    def record_approval(
        self,
        workspace_id: Id,
        plan_id: Id,
        *,
        actor_id: Id,
        decision: str,
        reason: str = "",
    ) -> None: ...


class InMemoryRemediationRepo:
    """Thread-unsafe in-memory repository for unit tests."""

    def __init__(self) -> None:
        self._versions: dict[Id, DatasetVersionRecord] = {}
        self._plans: dict[Id, tuple[Id, FixPlan]] = {}  # plan_id -> (workspace_id, plan)
        self._approvals: list[dict[str, str]] = []

    def create_initial_version(self, version: DatasetVersionRecord) -> DatasetVersionRecord:
        existing = self.list_versions(version.workspace_id, version.dataset_id)
        if existing:
            raise conflict("Dataset already has an initial version")
        self._versions[version.version_id] = version
        return version

    def get_version(
        self, workspace_id: Id, dataset_id: Id, version_id: Id
    ) -> DatasetVersionRecord | None:
        v = self._versions.get(version_id)
        if v is None or v.workspace_id != workspace_id or v.dataset_id != dataset_id:
            return None
        return v

    def get_head_version(self, workspace_id: Id, dataset_id: Id) -> DatasetVersionRecord | None:
        for v in self._versions.values():
            if v.workspace_id == workspace_id and v.dataset_id == dataset_id and v.is_head:
                return v
        return None

    def list_versions(self, workspace_id: Id, dataset_id: Id) -> list[DatasetVersionRecord]:
        items = [
            v
            for v in self._versions.values()
            if v.workspace_id == workspace_id and v.dataset_id == dataset_id
        ]
        return sorted(items, key=lambda v: v.version_num)

    def append_version(
        self,
        workspace_id: Id,
        dataset_id: Id,
        *,
        expected_head_id: Id,
        new_version: DatasetVersionRecord,
    ) -> DatasetVersionRecord:
        head = self.get_head_version(workspace_id, dataset_id)
        if head is None:
            raise not_found("Dataset head version", dataset_id)
        if head.version_id != expected_head_id:
            raise conflict(
                "Concurrent modification: head version has changed",
                {"expected_head_id": expected_head_id, "actual_head_id": head.version_id},
            )
        self._versions[head.version_id] = head.model_copy(update={"is_head": False})
        stored = new_version.model_copy(update={"is_head": True})
        self._versions[stored.version_id] = stored
        return stored

    def create_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan:
        self._plans[plan.plan_id] = (workspace_id, plan)
        return plan

    def get_plan(self, workspace_id: Id, plan_id: Id) -> FixPlan | None:
        entry = self._plans.get(plan_id)
        if entry is None or entry[0] != workspace_id:
            return None
        return entry[1]

    def update_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan:
        entry = self._plans.get(plan.plan_id)
        if entry is None or entry[0] != workspace_id:
            raise not_found("FixPlan", plan.plan_id)
        self._plans[plan.plan_id] = (workspace_id, plan)
        return plan

    def list_plans(self, workspace_id: Id, dataset_id: Id) -> list[FixPlan]:
        return [
            p for ws, p in self._plans.values() if ws == workspace_id and p.dataset_id == dataset_id
        ]

    def has_active_proposal(
        self,
        workspace_id: Id,
        dataset_id: Id,
        base_version_id: Id,
        *,
        exclude_plan_id: Id | None = None,
    ) -> bool:
        return any(
            ws == workspace_id
            and p.dataset_id == dataset_id
            and p.base_version_id == base_version_id
            and p.plan_id != exclude_plan_id
            and p.state in (FixState.PROPOSED, FixState.APPROVED)
            for ws, p in self._plans.values()
        )

    def record_approval(
        self,
        workspace_id: Id,
        plan_id: Id,
        *,
        actor_id: Id,
        decision: str,
        reason: str = "",
    ) -> None:
        self._approvals.append(
            {
                "approval_id": new_id(),
                "workspace_id": workspace_id,
                "plan_id": plan_id,
                "actor_id": actor_id,
                "decision": decision,
                "reason": reason,
            }
        )


def _row_to_version(row: DatasetVersionRow) -> DatasetVersionRecord:
    return DatasetVersionRecord(
        version_id=row.version_id,
        workspace_id=row.workspace_id,
        dataset_id=row.dataset_id,
        parent_version_id=row.parent_version_id,
        version_num=row.version_num,
        label=row.label,
        source_id=row.source_id,
        kind=SourceKind(row.source_kind),
        relation=row.relation,
        row_key=list(row.row_key or []),
        environment=Environment(row.environment),
        recipe=Recipe.model_validate(row.recipe_json) if row.recipe_json else Recipe(),
        is_head=row.is_head,
        created_by=row.created_by,
        created_at=row.created_at,
    )


def _row_to_plan(row: FixPlanRow) -> FixPlan:
    return FixPlan(
        plan_id=row.plan_id,
        dataset_id=row.dataset_id,
        base_version_id=row.base_version_id,
        issue_id=row.issue_id,
        recipe=Recipe.model_validate(row.recipe_json) if row.recipe_json else Recipe(),
        state=FixState(row.state),
        reason=row.reason,
        requested_by=row.requested_by,
        approved_by=row.approved_by,
        result_version_id=row.result_version_id,
    )


class SqlRemediationRepo:
    """SQLAlchemy 2.0 repository for ``dataset_versions``, ``fix_plans``, and ``fix_approvals``."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    def create_initial_version(self, version: DatasetVersionRecord) -> DatasetVersionRecord:
        with session_scope(self._factory) as session:
            row = DatasetVersionRow(
                version_id=version.version_id,
                workspace_id=version.workspace_id,
                dataset_id=version.dataset_id,
                parent_version_id=version.parent_version_id,
                version_num=version.version_num,
                label=version.label,
                source_id=version.source_id,
                source_kind=version.kind.value,
                relation=version.relation,
                row_key=list(version.row_key),
                environment=version.environment.value,
                recipe_json=version.recipe.model_dump(mode="json"),
                recipe_hash=version.recipe.recipe_hash,
                is_head=True,
                created_by=version.created_by,
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise conflict("Dataset already has an initial version") from exc
            return _row_to_version(row)

    def get_version(
        self, workspace_id: Id, dataset_id: Id, version_id: Id
    ) -> DatasetVersionRecord | None:
        with session_scope(self._factory) as session:
            stmt = select(DatasetVersionRow).where(
                DatasetVersionRow.workspace_id == workspace_id,
                DatasetVersionRow.dataset_id == dataset_id,
                DatasetVersionRow.version_id == version_id,
            )
            row = session.scalar(stmt)
            return _row_to_version(row) if row is not None else None

    def get_head_version(self, workspace_id: Id, dataset_id: Id) -> DatasetVersionRecord | None:
        with session_scope(self._factory) as session:
            stmt = select(DatasetVersionRow).where(
                DatasetVersionRow.workspace_id == workspace_id,
                DatasetVersionRow.dataset_id == dataset_id,
                DatasetVersionRow.is_head.is_(True),
            )
            row = session.scalar(stmt)
            return _row_to_version(row) if row is not None else None

    def list_versions(self, workspace_id: Id, dataset_id: Id) -> list[DatasetVersionRecord]:
        with session_scope(self._factory) as session:
            stmt = (
                select(DatasetVersionRow)
                .where(
                    DatasetVersionRow.workspace_id == workspace_id,
                    DatasetVersionRow.dataset_id == dataset_id,
                )
                .order_by(DatasetVersionRow.version_num.asc())
            )
            return [_row_to_version(r) for r in session.scalars(stmt).all()]

    def append_version(
        self,
        workspace_id: Id,
        dataset_id: Id,
        *,
        expected_head_id: Id,
        new_version: DatasetVersionRecord,
    ) -> DatasetVersionRecord:
        with session_scope(self._factory) as session:
            # Optimistic concurrency: flip is_head ONLY if expected_head_id is still head
            upd = (
                update(DatasetVersionRow)
                .where(
                    DatasetVersionRow.workspace_id == workspace_id,
                    DatasetVersionRow.dataset_id == dataset_id,
                    DatasetVersionRow.version_id == expected_head_id,
                    DatasetVersionRow.is_head.is_(True),
                )
                .values(is_head=False)
            )
            res = session.execute(upd)
            if getattr(res, "rowcount", 0) != 1:
                raise conflict(
                    "Concurrent modification: head version has changed",
                    {"expected_head_id": expected_head_id},
                )
            row = DatasetVersionRow(
                version_id=new_version.version_id,
                workspace_id=workspace_id,
                dataset_id=dataset_id,
                parent_version_id=new_version.parent_version_id,
                version_num=new_version.version_num,
                label=new_version.label,
                source_id=new_version.source_id,
                source_kind=new_version.kind.value,
                relation=new_version.relation,
                row_key=list(new_version.row_key),
                environment=new_version.environment.value,
                recipe_json=new_version.recipe.model_dump(mode="json"),
                recipe_hash=new_version.recipe.recipe_hash,
                is_head=True,
                created_by=new_version.created_by,
            )
            session.add(row)
            try:
                session.flush()
            except IntegrityError as exc:
                raise conflict("Concurrent version number conflict") from exc
            return _row_to_version(row)

    def create_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan:
        with session_scope(self._factory) as session:
            row = FixPlanRow(
                plan_id=plan.plan_id,
                workspace_id=workspace_id,
                dataset_id=plan.dataset_id,
                base_version_id=plan.base_version_id,
                issue_id=plan.issue_id,
                recipe_json=plan.recipe.model_dump(mode="json"),
                recipe_hash=plan.recipe.recipe_hash,
                state=plan.state.value,
                reason=plan.reason,
                requested_by=plan.requested_by,
                approved_by=plan.approved_by,
                result_version_id=plan.result_version_id,
            )
            session.add(row)
            session.flush()
            return _row_to_plan(row)

    def get_plan(self, workspace_id: Id, plan_id: Id) -> FixPlan | None:
        with session_scope(self._factory) as session:
            stmt = select(FixPlanRow).where(
                FixPlanRow.workspace_id == workspace_id,
                FixPlanRow.plan_id == plan_id,
            )
            row = session.scalar(stmt)
            return _row_to_plan(row) if row is not None else None

    def update_plan(self, workspace_id: Id, plan: FixPlan) -> FixPlan:
        with session_scope(self._factory) as session:
            stmt = select(FixPlanRow).where(
                FixPlanRow.workspace_id == workspace_id,
                FixPlanRow.plan_id == plan.plan_id,
            )
            row = session.scalar(stmt)
            if row is None:
                raise not_found("FixPlan", plan.plan_id)
            row.state = plan.state.value
            row.reason = plan.reason
            row.approved_by = plan.approved_by
            row.result_version_id = plan.result_version_id
            row.recipe_json = plan.recipe.model_dump(mode="json")
            row.recipe_hash = plan.recipe.recipe_hash
            session.flush()
            return _row_to_plan(row)

    def list_plans(self, workspace_id: Id, dataset_id: Id) -> list[FixPlan]:
        with session_scope(self._factory) as session:
            stmt = select(FixPlanRow).where(
                FixPlanRow.workspace_id == workspace_id,
                FixPlanRow.dataset_id == dataset_id,
            )
            return [_row_to_plan(r) for r in session.scalars(stmt).all()]

    def has_active_proposal(
        self,
        workspace_id: Id,
        dataset_id: Id,
        base_version_id: Id,
        *,
        exclude_plan_id: Id | None = None,
    ) -> bool:
        with session_scope(self._factory) as session:
            stmt = select(FixPlanRow.plan_id).where(
                FixPlanRow.workspace_id == workspace_id,
                FixPlanRow.dataset_id == dataset_id,
                FixPlanRow.base_version_id == base_version_id,
                FixPlanRow.state.in_([FixState.PROPOSED.value, FixState.APPROVED.value]),
            )
            if exclude_plan_id is not None:
                stmt = stmt.where(FixPlanRow.plan_id != exclude_plan_id)
            return session.scalar(stmt) is not None

    def record_approval(
        self,
        workspace_id: Id,
        plan_id: Id,
        *,
        actor_id: Id,
        decision: str,
        reason: str = "",
    ) -> None:
        with session_scope(self._factory) as session:
            session.add(
                FixApprovalRow(
                    approval_id=new_id(),
                    plan_id=plan_id,
                    workspace_id=workspace_id,
                    actor_id=actor_id,
                    decision=decision,
                    reason=reason,
                )
            )
            session.flush()
