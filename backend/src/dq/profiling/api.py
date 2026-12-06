"""FastAPI router for profiling endpoints."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from dq.contracts.models import DTO, ColumnProfile, DatasetRef, Id, Principal, SamplingPolicy
from dq.profiling.adapters.repo import ProfileRunRecord
from dq.profiling.domain.stats import ProfilingConfig
from dq.profiling.service import ProfilingService


class StartProfileRequest(DTO):
    """Request payload to start a profiling run."""

    ref: DatasetRef
    columns: list[str] | None = None
    sampling: SamplingPolicy = Field(default_factory=SamplingPolicy)
    config: ProfilingConfig = Field(default_factory=ProfilingConfig)
    force: bool = False


class StartProfileResponse(DTO):
    """Response returned when a profiling run is started."""

    job_id: Id


def create_profiling_router(
    get_service: Callable[[], ProfilingService],
    get_principal: Callable[[], Principal],
) -> APIRouter:
    """Create the profiling APIRouter with injected service and principal providers."""
    router = APIRouter(prefix="/profiling", tags=["profiling"])

    @router.post(
        "/runs",
        response_model=StartProfileResponse,
        status_code=status.HTTP_202_ACCEPTED,
        operation_id="profiling_start_run",
    )
    def start_run(
        body: StartProfileRequest,
        service: Annotated[ProfilingService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> StartProfileResponse:
        job_id = service.start_run(
            principal,
            body.ref,
            columns=body.columns,
            sampling=body.sampling,
            config=body.config,
            force=body.force,
        )
        return StartProfileResponse(job_id=job_id)

    @router.get(
        "/runs/{run_id}",
        response_model=ProfileRunRecord,
        operation_id="profiling_get_run",
    )
    def get_run(
        run_id: Id,
        service: Annotated[ProfilingService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> ProfileRunRecord:
        return service.get_run(principal, run_id)

    @router.get(
        "/datasets/{dataset_id}/latest",
        response_model=ProfileRunRecord,
        operation_id="profiling_get_latest_run",
    )
    def get_latest_run(
        dataset_id: Id,
        service: Annotated[ProfilingService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
        version_id: Annotated[Id | None, Query()] = None,
    ) -> ProfileRunRecord:
        return service.get_latest_run(principal, dataset_id, version_id=version_id)

    @router.get(
        "/runs/{run_id}/columns/{column_name}",
        response_model=ColumnProfile,
        operation_id="profiling_get_column_detail",
    )
    def get_column_detail(
        run_id: Id,
        column_name: str,
        service: Annotated[ProfilingService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
    ) -> ColumnProfile:
        return service.get_column_detail(principal, run_id, column_name)

    return router


__all__ = ["StartProfileRequest", "StartProfileResponse", "create_profiling_router"]
