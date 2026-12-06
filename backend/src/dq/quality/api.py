"""FastAPI router for quality assessments, rules, issues, and investigate (T4.10)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from dq.contracts.enums import Dimension, IssueStatus, Severity
from dq.contracts.models import (
    AffectedRow,
    Assessment,
    DatasetRef,
    Id,
    Issue,
    Page,
    Principal,
    Relationship,
    RuleSpec,
    TableProfile,
)
from dq.platform.errors import not_found
from dq.quality.service import QualityService

router = APIRouter(prefix="/quality", tags=["quality"])


def get_quality_service() -> QualityService:
    """Dependency placeholder overridden by app wiring (T8) or tests."""
    raise RuntimeError("QualityService dependency not configured")


def get_current_principal() -> Principal:
    """Dependency placeholder overridden by auth middleware/dependency (T8) or tests."""
    raise RuntimeError("Principal dependency not configured")


def get_dataset_ref_resolver() -> Callable[[Id, Id | None], DatasetRef]:
    """Dependency placeholder resolving ``(dataset_id, version_id) -> DatasetRef``."""
    raise RuntimeError("DatasetRef resolver dependency not configured")


ServiceDep = Annotated[QualityService, Depends(get_quality_service)]
PrincipalDep = Annotated[Principal, Depends(get_current_principal)]
RefResolverDep = Annotated[Callable[[Id, Id | None], DatasetRef], Depends(get_dataset_ref_resolver)]


class RuleCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: Id
    dataset_id: Id | None = None
    rule_code: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=255)
    dimension: Dimension
    predicate: dict[str, Any]
    severity: Severity = Severity.MEDIUM
    warn_pct: float = 0.1
    fail_pct: float = 1.0
    description: str = ""
    available_columns: list[str] | None = None


class RuleUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: Id
    name: str | None = None
    predicate: dict[str, Any] | None = None
    severity: Severity | None = None
    warn_pct: float | None = None
    fail_pct: float | None = None
    description: str | None = None
    available_columns: list[str] | None = None


class RuleWithVersionResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    rule: RuleSpec
    version: int


class AssessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: Id
    dataset_id: Id
    version_id: Id | None = None
    rules: list[RuleSpec] | None = None
    profile: TableProfile | None = None
    relationships: list[Relationship] = Field(default_factory=list)
    key_sample: int = Field(default=20, ge=0, le=200)


class IssueDispositionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: Id
    status: IssueStatus
    reason: str = ""


class AcceptValueRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: Id
    column: str = Field(min_length=1)
    value: str
    reason: str = ""


class AcceptValueResponse(BaseModel):
    model_config = ConfigDict(frozen=True)

    value_hash: str


@router.post("/rules", response_model=RuleWithVersionResponse, operation_id="quality_create_rule")
def create_rule(
    body: RuleCreateRequest,
    svc: ServiceDep,
    principal: PrincipalDep,
) -> RuleWithVersionResponse:
    rule, version = svc.create_custom_rule(
        principal,
        workspace_id=body.workspace_id,
        dataset_id=body.dataset_id,
        rule_code=body.rule_code,
        name=body.name,
        dimension=body.dimension,
        predicate_data=body.predicate,
        severity=body.severity,
        warn_pct=body.warn_pct,
        fail_pct=body.fail_pct,
        description=body.description,
        available_columns=body.available_columns,
    )
    return RuleWithVersionResponse(rule=rule, version=version)


@router.get("/rules", response_model=list[RuleSpec], operation_id="quality_list_rules")
def list_rules(
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
    dataset_id: Annotated[Id | None, Query()] = None,
    enabled_only: Annotated[bool, Query()] = False,
) -> list[RuleSpec]:
    return svc.list_rules(
        principal,
        workspace_id=workspace_id,
        dataset_id=dataset_id,
        enabled_only=enabled_only,
    )


@router.get("/rules/{rule_id}", response_model=RuleSpec, operation_id="quality_get_rule")
def get_rule(
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> RuleSpec:
    return svc.get_rule(principal, workspace_id=workspace_id, rule_id=rule_id)


@router.patch(
    "/rules/{rule_id}",
    response_model=RuleWithVersionResponse,
    operation_id="quality_update_rule",
)
def update_rule(
    rule_id: Id,
    body: RuleUpdateRequest,
    svc: ServiceDep,
    principal: PrincipalDep,
) -> RuleWithVersionResponse:
    rule, version = svc.update_custom_rule(
        principal,
        workspace_id=body.workspace_id,
        rule_id=rule_id,
        name=body.name,
        predicate_data=body.predicate,
        severity=body.severity,
        warn_pct=body.warn_pct,
        fail_pct=body.fail_pct,
        description=body.description,
        available_columns=body.available_columns,
    )
    return RuleWithVersionResponse(rule=rule, version=version)


@router.post("/rules/{rule_id}/enable", response_model=RuleSpec, operation_id="quality_enable_rule")
def enable_rule(
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> RuleSpec:
    return svc.set_rule_enabled(principal, workspace_id=workspace_id, rule_id=rule_id, enabled=True)


@router.post(
    "/rules/{rule_id}/disable", response_model=RuleSpec, operation_id="quality_disable_rule"
)
def disable_rule(
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> RuleSpec:
    return svc.set_rule_enabled(
        principal, workspace_id=workspace_id, rule_id=rule_id, enabled=False
    )


@router.delete("/rules/{rule_id}", status_code=204, operation_id="quality_delete_rule")
def delete_rule(
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> None:
    svc.delete_rule(principal, workspace_id=workspace_id, rule_id=rule_id)


@router.post("/assessments", response_model=Assessment, operation_id="quality_run_assessment")
def run_assessment(
    body: AssessRequest,
    svc: ServiceDep,
    principal: PrincipalDep,
    resolve_ref: RefResolverDep,
) -> Assessment:
    ref = resolve_ref(body.dataset_id, body.version_id)
    if ref is None:
        raise not_found("dataset", body.dataset_id)
    return svc.assess(
        principal,
        workspace_id=body.workspace_id,
        ref=ref,
        rules=body.rules,
        profile=body.profile,
        relationships=body.relationships,
        key_sample=body.key_sample,
    )


@router.get(
    "/assessments/{assessment_id}",
    response_model=Assessment,
    operation_id="quality_get_assessment",
)
def get_assessment(
    assessment_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> Assessment:
    return svc.get_assessment(principal, workspace_id=workspace_id, assessment_id=assessment_id)


@router.get(
    "/datasets/{dataset_id}/assessments/latest",
    response_model=Assessment,
    operation_id="quality_get_latest_assessment",
)
def get_latest_assessment(
    dataset_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
) -> Assessment:
    return svc.get_latest_assessment(principal, workspace_id=workspace_id, dataset_id=dataset_id)


@router.get("/issues", response_model=list[Issue], operation_id="quality_list_issues")
def list_issues(
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
    dataset_id: Annotated[Id | None, Query()] = None,
    status: Annotated[IssueStatus | None, Query()] = None,
) -> list[Issue]:
    return svc.list_issues(
        principal, workspace_id=workspace_id, dataset_id=dataset_id, status=status
    )


@router.post(
    "/issues/{issue_id}/disposition",
    response_model=Issue,
    operation_id="quality_disposition_issue",
)
def disposition_issue(
    issue_id: Id,
    body: IssueDispositionRequest,
    svc: ServiceDep,
    principal: PrincipalDep,
) -> Issue:
    return svc.disposition_issue(
        principal,
        workspace_id=body.workspace_id,
        issue_id=issue_id,
        status=body.status,
        reason=body.reason,
    )


@router.post(
    "/datasets/{dataset_id}/rules/{rule_id}/accepted-values",
    response_model=AcceptValueResponse,
    operation_id="quality_accept_value",
)
def accept_value(
    dataset_id: Id,
    rule_id: Id,
    body: AcceptValueRequest,
    svc: ServiceDep,
    principal: PrincipalDep,
) -> AcceptValueResponse:
    val_hash = svc.mark_value_accepted(
        principal,
        workspace_id=body.workspace_id,
        dataset_id=dataset_id,
        rule_id=rule_id,
        column=body.column,
        value=body.value,
        reason=body.reason,
    )
    return AcceptValueResponse(value_hash=val_hash)


@router.get(
    "/datasets/{dataset_id}/rules/{rule_id}/affected-rows",
    response_model=Page[AffectedRow],
    operation_id="quality_list_affected_rows",
)
def list_affected_rows(  # noqa: PLR0917
    dataset_id: Id,
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
    resolve_ref: RefResolverDep,
    version_id: Annotated[Id | None, Query()] = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    search: Annotated[str | None, Query()] = None,
    flag_reason: Annotated[str | None, Query()] = None,
) -> Page[AffectedRow]:
    ref = resolve_ref(dataset_id, version_id)
    return svc.list_affected_rows(
        principal,
        workspace_id=workspace_id,
        ref=ref,
        rule_id=rule_id,
        offset=offset,
        limit=limit,
        search=search,
        flag_reason=flag_reason,
    )


@router.get(
    "/datasets/{dataset_id}/rules/{rule_id}/affected-rows/export",
    operation_id="quality_export_affected_rows",
)
def export_affected_rows(  # noqa: PLR0917
    dataset_id: Id,
    rule_id: Id,
    workspace_id: Annotated[Id, Query()],
    svc: ServiceDep,
    principal: PrincipalDep,
    resolve_ref: RefResolverDep,
    version_id: Annotated[Id | None, Query()] = None,
    fmt: Annotated[Literal["csv", "jsonl"], Query()] = "csv",
    search: Annotated[str | None, Query()] = None,
    flag_reason: Annotated[str | None, Query()] = None,
    max_rows: Annotated[int, Query(ge=1, le=100_000)] = 100_000,
) -> StreamingResponse:
    ref = resolve_ref(dataset_id, version_id)
    stream = svc.export_affected_rows(
        principal,
        workspace_id=workspace_id,
        ref=ref,
        rule_id=rule_id,
        fmt=fmt,
        search=search,
        flag_reason=flag_reason,
        max_rows=max_rows,
    )
    media_type = "text/csv" if fmt == "csv" else "application/x-ndjson"
    ext = "csv" if fmt == "csv" else "jsonl"
    return StreamingResponse(
        stream,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="affected_{rule_id}.{ext}"'},
    )
