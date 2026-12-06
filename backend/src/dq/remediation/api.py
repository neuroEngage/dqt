"""FastAPI router for remediation handlers, previews, fix plans, and dataset versions."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from dq.contracts.models import (
    FixPlan,
    FixPreview,
    Id,
    Principal,
    RecipeStep,
    TableProfile,
)
from dq.platform.errors import unauthenticated
from dq.remediation.adapters.repo import DatasetVersionRecord
from dq.remediation.domain.handlers import HandlerMetadata
from dq.remediation.service import RemediationService


def get_remediation_service() -> RemediationService:
    """Dependency placeholder overridden by the API composition root."""
    raise RuntimeError("RemediationService dependency is not configured")


def get_current_principal() -> Principal:
    """Dependency placeholder overridden by the API auth dependency."""
    raise unauthenticated()


class PreviewRequest(BaseModel):
    step: RecipeStep
    profile: TableProfile | None = None
    sample_limit: int = Field(default=1000, ge=1, le=50_000)
    preview_limit: int = Field(default=20, ge=1, le=200)
    allow_raw_pii: bool = False


class CreatePlanRequest(BaseModel):
    base_version_id: Id
    steps: list[RecipeStep]
    profile: TableProfile | None = None
    columns: list[str] | None = None
    issue_id: Id | None = None
    reason: str = ""


class RejectPlanRequest(BaseModel):
    reason: str


class ApplyOrRevertResponse(BaseModel):
    plan: FixPlan
    version: DatasetVersionRecord


router = APIRouter(prefix="/remediation", tags=["remediation"])


@router.get("/handlers", response_model=list[HandlerMetadata], operation_id="listFixHandlers")
def list_handlers(
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> list[HandlerMetadata]:
    """List all registered FixHandlers and their parameter schemas."""
    return service.list_handlers(principal)


@router.post("/recommendations", operation_id="recommendFixes")
def recommend_fixes(
    profile: TableProfile,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> list[dict[str, Any]]:
    """Recommend deterministic fixes for a profiled dataset."""
    return service.recommend_fixes(principal, profile)


@router.post(
    "/datasets/{dataset_id}/versions/{version_id}/preview",
    response_model=FixPreview,
    operation_id="previewFix",
)
def preview_fix(
    dataset_id: Id,
    version_id: Id,
    body: PreviewRequest,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> FixPreview:
    """Preview a single fix step on a dataset version."""
    return service.preview_fix(
        principal,
        dataset_id,
        version_id,
        body.step,
        profile=body.profile,
        sample_limit=body.sample_limit,
        preview_limit=body.preview_limit,
        allow_raw_pii=body.allow_raw_pii,
    )


@router.get(
    "/datasets/{dataset_id}/versions",
    response_model=list[DatasetVersionRecord],
    operation_id="listDatasetVersions",
)
def list_versions(
    dataset_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> list[DatasetVersionRecord]:
    """List all immutable versions for a dataset."""
    return service.list_versions(principal, dataset_id)


@router.post(
    "/datasets/{dataset_id}/versions/{target_version_id}/restore",
    response_model=DatasetVersionRecord,
    operation_id="restoreDatasetVersion",
)
def restore_version(
    dataset_id: Id,
    target_version_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> DatasetVersionRecord:
    """Restore an earlier version as a new head version."""
    return service.restore_version(principal, dataset_id, target_version_id)


@router.post(
    "/datasets/{dataset_id}/plans",
    response_model=FixPlan,
    operation_id="createFixPlan",
)
def create_plan(
    dataset_id: Id,
    body: CreatePlanRequest,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> FixPlan:
    """Create a FixPlan in DRAFT state."""
    return service.create_plan(
        principal,
        dataset_id=dataset_id,
        base_version_id=body.base_version_id,
        steps=body.steps,
        profile=body.profile,
        columns=body.columns,
        issue_id=body.issue_id,
        reason=body.reason,
    )


@router.get(
    "/datasets/{dataset_id}/plans",
    response_model=list[FixPlan],
    operation_id="listFixPlans",
)
def list_plans(
    dataset_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> list[FixPlan]:
    """List all FixPlans for a dataset."""
    return service.list_plans(principal, dataset_id)


@router.post(
    "/plans/{plan_id}/submit",
    response_model=FixPlan,
    operation_id="submitFixPlan",
)
def submit_plan(
    plan_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> FixPlan:
    """Submit a DRAFT FixPlan for approval."""
    return service.submit_plan(principal, plan_id)


@router.post(
    "/plans/{plan_id}/approve",
    response_model=FixPlan,
    operation_id="approveFixPlan",
)
def approve_plan(
    plan_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> FixPlan:
    """Approve a PROPOSED FixPlan (idempotent, maker-checker enforced)."""
    return service.approve_plan(principal, plan_id)


@router.post(
    "/plans/{plan_id}/reject",
    response_model=FixPlan,
    operation_id="rejectFixPlan",
)
def reject_plan(
    plan_id: Id,
    body: RejectPlanRequest,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> FixPlan:
    """Reject a PROPOSED FixPlan with a mandatory reason."""
    return service.reject_plan(principal, plan_id, reason=body.reason)


@router.post(
    "/plans/{plan_id}/apply",
    response_model=ApplyOrRevertResponse,
    operation_id="applyFixPlan",
)
def apply_plan(
    plan_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> ApplyOrRevertResponse:
    """Apply an APPROVED FixPlan, creating a new immutable head version."""
    plan, version = service.apply_plan(principal, plan_id)
    return ApplyOrRevertResponse(plan=plan, version=version)


@router.post(
    "/plans/{plan_id}/revert",
    response_model=ApplyOrRevertResponse,
    operation_id="revertFixPlan",
)
def revert_plan(
    plan_id: Id,
    principal: Principal = Depends(get_current_principal),  # noqa: B008
    service: RemediationService = Depends(get_remediation_service),  # noqa: B008
) -> ApplyOrRevertResponse:
    """Revert an APPLIED FixPlan, creating a new head version with the base recipe."""
    plan, version = service.revert_plan(principal, plan_id)
    return ApplyOrRevertResponse(plan=plan, version=version)
