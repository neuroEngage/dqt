"""FastAPI router for the insights module (T6.7)."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from dq.contracts.enums import Environment, Permission
from dq.contracts.models import (
    DTO,
    Assessment,
    AuditEvent,
    Id,
    Issue,
    Principal,
    TableProfile,
    VersionSnapshot,
)
from dq.insights.domain.types import (
    ComparisonOutput,
    MetricDirection,
    ReportFormat,
    ReportModel,
    SavedMetricSpec,
)
from dq.insights.service import InsightsService


class CaptureSnapshotRequest(DTO):
    dataset_id: Id
    version_id: Id
    label: str
    parent_version_id: Id | None = None
    recipe_hash: str = ""
    profile: TableProfile | None = None
    assessment: Assessment | None = None
    environment: Environment | None = None


class CreateSavedMetricRequest(DTO):
    name: str
    sql: str
    unit: str = ""
    direction: MetricDirection = MetricDirection.NEUTRAL
    description: str = ""


class UpdateSavedMetricRequest(DTO):
    name: str | None = None
    sql: str | None = None
    unit: str | None = None
    direction: MetricDirection | None = None
    description: str | None = None


class CompareRequest(DTO):
    baseline_version_id: Id
    current_version_id: Id


class GenerateReportRequest(DTO):
    version_id: Id
    baseline_version_id: Id | None = None
    issues: list[Issue] = Field(default_factory=list)
    audit_events: list[AuditEvent] = Field(default_factory=list)


def create_insights_router(
    *,
    get_service: object,
    get_principal: object,
    require_permission: object | None = None,
) -> APIRouter:
    """Build the FastAPI router for insights endpoints.

    ``get_service`` and ``get_principal`` are FastAPI dependency callables.
    """
    router = APIRouter(prefix="/insights", tags=["insights"])

    def _perm_dep(perm: Permission) -> list[Any]:
        if callable(require_permission):
            return [Depends(require_permission(perm))]
        return []

    @router.post(
        "/snapshots",
        response_model=VersionSnapshot,
        operation_id="insights_capture_snapshot",
        dependencies=_perm_dep(Permission.REPORT_GENERATE),
    )
    def capture_snapshot(
        body: CaptureSnapshotRequest,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> VersionSnapshot:
        return service.capture_snapshot(
            principal,
            dataset_id=body.dataset_id,
            version_id=body.version_id,
            label=body.label,
            parent_version_id=body.parent_version_id,
            recipe_hash=body.recipe_hash,
            profile=body.profile,
            assessment=body.assessment,
            environment=body.environment,
        )

    @router.get(
        "/snapshots/{version_id}",
        response_model=VersionSnapshot,
        operation_id="insights_get_snapshot",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def get_snapshot(
        version_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> VersionSnapshot:
        return service.get_snapshot(principal, version_id)

    @router.get(
        "/datasets/{dataset_id}/snapshots",
        response_model=list[VersionSnapshot],
        operation_id="insights_list_snapshots",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def list_snapshots(
        dataset_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> list[VersionSnapshot]:
        return service.list_snapshots(principal, dataset_id)

    @router.post(
        "/datasets/{dataset_id}/metrics",
        response_model=SavedMetricSpec,
        operation_id="insights_create_saved_metric",
        dependencies=_perm_dep(Permission.REPORT_GENERATE),
    )
    def create_saved_metric(
        dataset_id: Id,
        body: CreateSavedMetricRequest,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> SavedMetricSpec:
        return service.create_saved_metric(
            principal,
            dataset_id=dataset_id,
            name=body.name,
            sql=body.sql,
            unit=body.unit,
            direction=body.direction,
            description=body.description,
        )

    @router.get(
        "/datasets/{dataset_id}/metrics",
        response_model=list[SavedMetricSpec],
        operation_id="insights_list_saved_metrics",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def list_saved_metrics(
        dataset_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> list[SavedMetricSpec]:
        return service.list_saved_metrics(principal, dataset_id)

    @router.get(
        "/metrics/{metric_id}",
        response_model=SavedMetricSpec,
        operation_id="insights_get_saved_metric",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def get_saved_metric(
        metric_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> SavedMetricSpec:
        return service.get_saved_metric(principal, metric_id)

    @router.patch(
        "/metrics/{metric_id}",
        response_model=SavedMetricSpec,
        operation_id="insights_update_saved_metric",
        dependencies=_perm_dep(Permission.REPORT_GENERATE),
    )
    def update_saved_metric(
        metric_id: Id,
        body: UpdateSavedMetricRequest,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> SavedMetricSpec:
        return service.update_saved_metric(
            principal,
            metric_id,
            name=body.name,
            sql=body.sql,
            unit=body.unit,
            direction=body.direction,
            description=body.description,
        )

    @router.delete(
        "/metrics/{metric_id}",
        status_code=204,
        operation_id="insights_delete_saved_metric",
        dependencies=_perm_dep(Permission.REPORT_GENERATE),
    )
    def delete_saved_metric(
        metric_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> Response:
        service.delete_saved_metric(principal, metric_id)
        return Response(status_code=204)

    @router.post(
        "/compare",
        response_model=ComparisonOutput,
        operation_id="insights_compare_versions",
        dependencies=_perm_dep(Permission.COMPARE_RUN),
    )
    def compare_versions(
        body: CompareRequest,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> ComparisonOutput:
        return service.compare(
            principal,
            baseline_version_id=body.baseline_version_id,
            current_version_id=body.current_version_id,
        )

    @router.post(
        "/reports",
        response_model=ReportModel,
        operation_id="insights_generate_report",
        dependencies=_perm_dep(Permission.REPORT_GENERATE),
    )
    def generate_report(
        body: GenerateReportRequest,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> ReportModel:
        return service.generate_report(
            principal,
            version_id=body.version_id,
            baseline_version_id=body.baseline_version_id,
            issues=body.issues,
            audit_events=body.audit_events,
        )

    @router.get(
        "/reports/{report_id}",
        response_model=ReportModel,
        operation_id="insights_get_report",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def get_report(
        report_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
    ) -> ReportModel:
        return service.get_report(principal, report_id)

    @router.get(
        "/reports/{report_id}/download",
        operation_id="insights_download_report",
        dependencies=_perm_dep(Permission.REPORT_READ),
    )
    def download_report(
        report_id: Id,
        principal: Annotated[Principal, Depends(get_principal)],
        service: Annotated[InsightsService, Depends(get_service)],
        fmt: Annotated[ReportFormat, Query(alias="format")] = ReportFormat.HTML,
    ) -> Response:
        payload, media_type = service.export_report(principal, report_id, fmt)
        ext = "csv" if fmt in (ReportFormat.ISSUES_CSV, ReportFormat.REMEDIATION_CSV) else fmt.value
        return Response(
            content=payload,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="report-{report_id}.{ext}"'},
        )

    return router
