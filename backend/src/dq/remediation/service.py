"""Remediation application service: handlers, previews, versions, FixPlan workflow, export."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal

from dq.contracts.enums import Environment, FixState, Permission, SourceKind
from dq.contracts.models import (
    AuditEvent,
    DatasetRef,
    FixPlan,
    FixPreview,
    Id,
    Principal,
    Recipe,
    RecipeStep,
    TableProfile,
)
from dq.contracts.ports import AuditLog, Authorizer, Clock, DatasetReader, ProgressReporter
from dq.platform.errors import conflict, forbidden, not_found, validation_error
from dq.platform.ids import new_id
from dq.remediation.adapters.export import (
    DEFAULT_MAX_EXPORT_BYTES,
    DisabledSandboxWriter,
    ExportResult,
    SandboxWriter,
    export_version,
)
from dq.remediation.adapters.polars_handlers import PolarsRemediationAdapter
from dq.remediation.adapters.repo import (
    DatasetVersionRecord,
    InMemoryRemediationRepo,
    RemediationRepository,
)
from dq.remediation.domain.handlers import (
    FixHandlerRegistry,
    HandlerMetadata,
    default_registry,
)
from dq.remediation.domain.recipe import append_recipes, build_recipe, validate_recipe
from dq.remediation.domain.state_machine import (
    transition_to_applied,
    transition_to_approved,
    transition_to_proposed,
    transition_to_rejected,
    transition_to_reverted,
)


class RemediationService:
    """Orchestrates remediation handlers, dataset versions, FixPlans, and exports."""

    def __init__(
        self,
        *,
        repo: RemediationRepository | None = None,
        reader: DatasetReader | None = None,
        authorizer: Authorizer,
        audit_log: AuditLog,
        clock: Clock,
        registry: FixHandlerRegistry | None = None,
        sandbox_writer: SandboxWriter | None = None,
        on_version_created: Callable[[DatasetVersionRecord], None] | None = None,
    ) -> None:
        self._repo = repo or InMemoryRemediationRepo()
        self._reader = reader
        self._authorizer = authorizer
        self._audit = audit_log
        self._clock = clock
        self._registry = registry or default_registry()
        self._sandbox_writer = sandbox_writer or DisabledSandboxWriter()
        self._on_version_created = on_version_created

    @property
    def registry(self) -> FixHandlerRegistry:
        return self._registry

    def _ws(self, principal: Principal) -> Id:
        if not principal.workspace_id:
            raise validation_error("Principal must have an active workspace_id")
        return principal.workspace_id

    def _record_audit(
        self,
        principal: Principal,
        *,
        action: str,
        target_type: str,
        target_id: Id,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self._audit.record(
            AuditEvent(
                event_id=new_id(),
                at=self._clock.now(),
                actor_id=principal.user_id,
                workspace_id=principal.workspace_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail=detail or {},
            )
        )

    # ----------------------------------------------------------------- catalogue
    def list_handlers(self, principal: Principal) -> list[HandlerMetadata]:
        """Return metadata for all registered FixHandlers."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        return self._registry.list_metadata()

    def recommend_fixes(self, principal: Principal, profile: TableProfile) -> list[dict[str, Any]]:
        """Return deterministic fix recommendations for a ``TableProfile``."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        return self._registry.recommend_for_profile(profile)

    # ------------------------------------------------------------------ versions
    def register_initial_version(
        self,
        principal: Principal,
        *,
        dataset_id: Id,
        source_id: Id,
        kind: SourceKind,
        relation: str,
        row_key: Sequence[str] = (),
        environment: Environment = Environment.DEVELOPMENT,
        version_id: Id | None = None,
    ) -> DatasetVersionRecord:
        """Create immutable ``v1`` for a newly registered dataset."""
        self._authorizer.require(principal, Permission.DATASET_REGISTER)
        ws = self._ws(principal)
        v1 = DatasetVersionRecord(
            version_id=version_id or new_id(),
            workspace_id=ws,
            dataset_id=dataset_id,
            parent_version_id=None,
            version_num=1,
            label="v1",
            source_id=source_id,
            kind=kind,
            relation=relation,
            row_key=list(row_key),
            environment=environment,
            recipe=Recipe(),
            is_head=True,
            created_by=principal.user_id,
            created_at=self._clock.now(),
        )
        created = self._repo.create_initial_version(v1)
        self._record_audit(
            principal,
            action="version.created",
            target_type="dataset_version",
            target_id=created.version_id,
            detail={"dataset_id": dataset_id, "label": "v1"},
        )
        return created

    def list_versions(self, principal: Principal, dataset_id: Id) -> list[DatasetVersionRecord]:
        """List all immutable versions for ``dataset_id`` in ascending order."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        ws = self._ws(principal)
        return self._repo.list_versions(ws, dataset_id)

    def resolve_ref(
        self,
        principal: Principal,
        dataset_id: Id,
        version_id: Id | None = None,
    ) -> DatasetRef:
        """Resolve a ``DatasetRef`` for ``version_id`` (or current head if None)."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        ws = self._ws(principal)
        if version_id is None:
            ver = self._repo.get_head_version(ws, dataset_id)
            if ver is None:
                raise not_found("Dataset head version", dataset_id)
            return ver.to_dataset_ref()
        ver = self._repo.get_version(ws, dataset_id, version_id)
        if ver is None:
            raise not_found("DatasetVersion", version_id)
        return ver.to_dataset_ref()

    def restore_version(
        self,
        principal: Principal,
        dataset_id: Id,
        target_version_id: Id,
    ) -> DatasetVersionRecord:
        """Create a new head version whose recipe equals ``target_version_id``."""
        ws = self._ws(principal)
        target = self._repo.get_version(ws, dataset_id, target_version_id)
        if target is None:
            raise not_found("DatasetVersion", target_version_id)
        self._authorizer.require(principal, Permission.FIX_REVERT, environment=target.environment)
        head = self._repo.get_head_version(ws, dataset_id)
        if head is None:
            raise not_found("Dataset head version", dataset_id)

        next_num = head.version_num + 1
        restored = DatasetVersionRecord(
            version_id=new_id(),
            workspace_id=ws,
            dataset_id=dataset_id,
            parent_version_id=head.version_id,
            version_num=next_num,
            label=f"v{next_num}",
            source_id=head.source_id,
            kind=head.kind,
            relation=head.relation,
            row_key=list(head.row_key),
            environment=head.environment,
            recipe=target.recipe,
            is_head=True,
            created_by=principal.user_id,
            created_at=self._clock.now(),
        )
        created = self._repo.append_version(
            ws, dataset_id, expected_head_id=head.version_id, new_version=restored
        )
        self._record_audit(
            principal,
            action="version.restored",
            target_type="dataset_version",
            target_id=created.version_id,
            detail={
                "dataset_id": dataset_id,
                "label": created.label,
                "restored_from": target_version_id,
            },
        )
        if self._on_version_created is not None:
            self._on_version_created(created)
        return created

    # ------------------------------------------------------------------- preview
    def preview_fix(
        self,
        principal: Principal,
        dataset_id: Id,
        version_id: Id,
        step: RecipeStep,
        *,
        profile: TableProfile | None = None,
        sample_limit: int = 1000,
        preview_limit: int = 20,
        allow_raw_pii: bool = False,
    ) -> FixPreview:
        """Preview ``step`` on a sample of ``version_id`` without leaking masked values."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        if self._reader is None:
            raise validation_error("DatasetReader is not configured for previews")
        ws = self._ws(principal)
        ver = self._repo.get_version(ws, dataset_id, version_id)
        if ver is None:
            raise not_found("DatasetVersion", version_id)
        head = self._repo.get_head_version(ws, dataset_id)
        next_label = f"v{head.version_num + 1}" if head is not None else "v2"

        resolved_step = (
            self._registry.get(step.fix_type).resolve(step, profile)
            if profile is not None
            else step
        )
        adapter = PolarsRemediationAdapter(self._reader, self._registry)
        return adapter.preview_step(
            ver.to_dataset_ref(),
            resolved_step,
            profile=profile,
            sample_limit=sample_limit,
            preview_limit=preview_limit,
            next_version_label=next_label,
            allow_raw_pii=allow_raw_pii,
        )

    # ------------------------------------------------------------------ FixPlans
    def create_plan(
        self,
        principal: Principal,
        *,
        dataset_id: Id,
        base_version_id: Id,
        steps: Sequence[RecipeStep],
        profile: TableProfile | None = None,
        columns: Sequence[str] | None = None,
        issue_id: Id | None = None,
        reason: str = "",
    ) -> FixPlan:
        """Create a new ``FixPlan`` in ``DRAFT`` state."""
        self._authorizer.require(principal, Permission.FIX_PROPOSE)
        ws = self._ws(principal)
        base_ver = self._repo.get_version(ws, dataset_id, base_version_id)
        if base_ver is None:
            raise not_found("DatasetVersion", base_version_id)

        resolved_steps = (
            self._registry.resolve_steps(steps, profile) if profile is not None else list(steps)
        )
        recipe = build_recipe(resolved_steps)
        col_names = (
            list(columns)
            if columns is not None
            else ([c.name for c in profile.columns] if profile is not None else None)
        )
        if col_names is not None:
            validate_recipe(recipe, col_names, known_fix_types=self._registry.list_types())
        else:
            for idx, s in enumerate(recipe.steps):
                if not self._registry.has(s.fix_type):
                    raise validation_error(
                        f"Unknown fix_type {s.fix_type!r} at step {idx}",
                        {"step_index": idx, "fix_type": s.fix_type},
                    )

        plan = FixPlan(
            plan_id=new_id(),
            dataset_id=dataset_id,
            base_version_id=base_version_id,
            issue_id=issue_id,
            recipe=recipe,
            state=FixState.DRAFT,
            reason=reason,
            requested_by=principal.user_id,
        )
        stored = self._repo.create_plan(ws, plan)
        self._record_audit(
            principal,
            action="fix.created",
            target_type="fix_plan",
            target_id=stored.plan_id,
            detail={"dataset_id": dataset_id, "base_version_id": base_version_id},
        )
        return stored

    def submit_plan(self, principal: Principal, plan_id: Id) -> FixPlan:
        """Submit a ``DRAFT`` FixPlan (``DRAFT -> PROPOSED``)."""
        self._authorizer.require(principal, Permission.FIX_PROPOSE)
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        if plan.requested_by != principal.user_id and not principal.is_admin:
            raise forbidden("Only the proposer may submit this draft")

        head = self._repo.get_head_version(ws, plan.dataset_id)
        if head is None:
            raise not_found("Dataset head version", plan.dataset_id)

        if self._repo.has_active_proposal(
            ws, plan.dataset_id, plan.base_version_id, exclude_plan_id=plan.plan_id
        ):
            raise conflict(
                "Another active proposal already exists for this base version",
                {"base_version_id": plan.base_version_id},
            )

        updated = transition_to_proposed(plan, head_version_id=head.version_id)
        saved = self._repo.update_plan(ws, updated)
        self._record_audit(
            principal,
            action="fix.proposed",
            target_type="fix_plan",
            target_id=saved.plan_id,
            detail={"dataset_id": saved.dataset_id, "base_version_id": saved.base_version_id},
        )
        return saved

    def approve_plan(self, principal: Principal, plan_id: Id) -> FixPlan:
        """Approve a ``PROPOSED`` FixPlan (``PROPOSED -> APPROVED``). Idempotent."""
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        base_ver = self._repo.get_version(ws, plan.dataset_id, plan.base_version_id)
        if base_ver is None:
            raise not_found("DatasetVersion", plan.base_version_id)

        self._authorizer.require(
            principal, Permission.FIX_APPROVE, environment=base_ver.environment
        )
        self._authorizer.require_distinct_actor(plan.requested_by, principal.user_id)

        head = self._repo.get_head_version(ws, plan.dataset_id)
        if head is None:
            raise not_found("Dataset head version", plan.dataset_id)

        updated, was_noop = transition_to_approved(
            plan, actor_id=principal.user_id, head_version_id=head.version_id
        )
        if was_noop:
            return updated

        saved = self._repo.update_plan(ws, updated)
        self._repo.record_approval(
            ws, saved.plan_id, actor_id=principal.user_id, decision="approved"
        )
        self._record_audit(
            principal,
            action="fix.approved",
            target_type="fix_plan",
            target_id=saved.plan_id,
            detail={"dataset_id": saved.dataset_id, "base_version_id": saved.base_version_id},
        )
        return saved

    def reject_plan(self, principal: Principal, plan_id: Id, *, reason: str) -> FixPlan:
        """Reject a ``PROPOSED`` FixPlan (``PROPOSED -> REJECTED``). Requires reason."""
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        base_ver = self._repo.get_version(ws, plan.dataset_id, plan.base_version_id)
        if base_ver is None:
            raise not_found("DatasetVersion", plan.base_version_id)

        self._authorizer.require(
            principal, Permission.FIX_APPROVE, environment=base_ver.environment
        )
        self._authorizer.require_distinct_actor(plan.requested_by, principal.user_id)

        updated = transition_to_rejected(plan, reason=reason)
        saved = self._repo.update_plan(ws, updated)
        self._repo.record_approval(
            ws,
            saved.plan_id,
            actor_id=principal.user_id,
            decision="rejected",
            reason=saved.reason,
        )
        self._record_audit(
            principal,
            action="fix.rejected",
            target_type="fix_plan",
            target_id=saved.plan_id,
            detail={"dataset_id": saved.dataset_id, "reason": saved.reason},
        )
        return saved

    def apply_plan(self, principal: Principal, plan_id: Id) -> tuple[FixPlan, DatasetVersionRecord]:
        """Apply an ``APPROVED`` FixPlan, creating the next immutable head version."""
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        base_ver = self._repo.get_version(ws, plan.dataset_id, plan.base_version_id)
        if base_ver is None:
            raise not_found("DatasetVersion", plan.base_version_id)

        self._authorizer.require(
            principal, Permission.FIX_APPROVE, environment=base_ver.environment
        )

        head = self._repo.get_head_version(ws, plan.dataset_id)
        if head is None:
            raise not_found("Dataset head version", plan.dataset_id)

        new_version_id = new_id()
        updated_plan = transition_to_applied(
            plan, head_version_id=head.version_id, result_version_id=new_version_id
        )

        cumulative = append_recipes(base_ver.recipe, plan.recipe.steps)
        next_num = head.version_num + 1
        new_version = DatasetVersionRecord(
            version_id=new_version_id,
            workspace_id=ws,
            dataset_id=plan.dataset_id,
            parent_version_id=head.version_id,
            version_num=next_num,
            label=f"v{next_num}",
            source_id=head.source_id,
            kind=head.kind,
            relation=head.relation,
            row_key=list(head.row_key),
            environment=head.environment,
            recipe=cumulative,
            is_head=True,
            created_by=principal.user_id,
            created_at=self._clock.now(),
        )
        created_ver = self._repo.append_version(
            ws, plan.dataset_id, expected_head_id=head.version_id, new_version=new_version
        )
        saved_plan = self._repo.update_plan(ws, updated_plan)

        self._record_audit(
            principal,
            action="fix.applied",
            target_type="fix_plan",
            target_id=saved_plan.plan_id,
            detail={
                "dataset_id": saved_plan.dataset_id,
                "result_version_id": created_ver.version_id,
            },
        )
        self._record_audit(
            principal,
            action="version.created",
            target_type="dataset_version",
            target_id=created_ver.version_id,
            detail={"dataset_id": saved_plan.dataset_id, "label": created_ver.label},
        )
        if self._on_version_created is not None:
            self._on_version_created(created_ver)
        return saved_plan, created_ver

    def revert_plan(
        self, principal: Principal, plan_id: Id
    ) -> tuple[FixPlan, DatasetVersionRecord]:
        """Revert an ``APPLIED`` FixPlan, creating a new head equal to its base recipe."""
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        base_ver = self._repo.get_version(ws, plan.dataset_id, plan.base_version_id)
        if base_ver is None:
            raise not_found("DatasetVersion", plan.base_version_id)

        self._authorizer.require(principal, Permission.FIX_REVERT, environment=base_ver.environment)

        updated_plan = transition_to_reverted(plan)
        head = self._repo.get_head_version(ws, plan.dataset_id)
        if head is None:
            raise not_found("Dataset head version", plan.dataset_id)

        next_num = head.version_num + 1
        reverted_ver = DatasetVersionRecord(
            version_id=new_id(),
            workspace_id=ws,
            dataset_id=plan.dataset_id,
            parent_version_id=head.version_id,
            version_num=next_num,
            label=f"v{next_num}",
            source_id=head.source_id,
            kind=head.kind,
            relation=head.relation,
            row_key=list(head.row_key),
            environment=head.environment,
            recipe=base_ver.recipe,
            is_head=True,
            created_by=principal.user_id,
            created_at=self._clock.now(),
        )
        created_ver = self._repo.append_version(
            ws, plan.dataset_id, expected_head_id=head.version_id, new_version=reverted_ver
        )
        saved_plan = self._repo.update_plan(ws, updated_plan)

        self._record_audit(
            principal,
            action="fix.reverted",
            target_type="fix_plan",
            target_id=saved_plan.plan_id,
            detail={
                "dataset_id": saved_plan.dataset_id,
                "result_version_id": created_ver.version_id,
            },
        )
        self._record_audit(
            principal,
            action="version.created",
            target_type="dataset_version",
            target_id=created_ver.version_id,
            detail={"dataset_id": saved_plan.dataset_id, "label": created_ver.label},
        )
        if self._on_version_created is not None:
            self._on_version_created(created_ver)
        return saved_plan, created_ver

    def get_plan(self, principal: Principal, plan_id: Id) -> FixPlan:
        """Fetch a ``FixPlan`` by ID within the principal's workspace."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        ws = self._ws(principal)
        plan = self._repo.get_plan(ws, plan_id)
        if plan is None:
            raise not_found("FixPlan", plan_id)
        return plan

    def list_plans(self, principal: Principal, dataset_id: Id) -> list[FixPlan]:
        """List all ``FixPlan``s for ``dataset_id`` within the principal's workspace."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        ws = self._ws(principal)
        return self._repo.list_plans(ws, dataset_id)

    # -------------------------------------------------------------------- export
    def export_dataset_version(
        self,
        principal: Principal,
        dataset_id: Id,
        version_id: Id,
        output_path: Path,
        *,
        fmt: Literal["parquet", "csv"] = "parquet",
        max_bytes: int = DEFAULT_MAX_EXPORT_BYTES,
        progress: ProgressReporter | None = None,
    ) -> ExportResult:
        """Materialize a version to Parquet/CSV with permission check and size cap."""
        self._authorizer.require(principal, Permission.REPORT_EXPORT_ROWS)
        if self._reader is None:
            raise validation_error("DatasetReader is not configured for export")
        ref = self.resolve_ref(principal, dataset_id, version_id)
        return export_version(
            self._reader,
            ref,
            output_path,
            fmt=fmt,
            max_bytes=max_bytes,
            progress=progress,
        )

    def write_to_sandbox(
        self,
        principal: Principal,
        dataset_id: Id,
        version_id: Id,
        *,
        schema: str,
        table: str,
    ) -> None:
        """Write a version to a sandbox schema (disabled by default)."""
        self._authorizer.require(principal, Permission.FIX_APPROVE)
        ref = self.resolve_ref(principal, dataset_id, version_id)
        self._sandbox_writer.write_version(ref, schema=schema, table=table)
