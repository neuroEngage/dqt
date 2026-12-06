"""FastAPI router for polling and cancelling jobs (T7.8; polling only, no websockets)."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends

from dq.contracts.enums import Permission
from dq.contracts.models import Id, JobInfo, Principal
from dq.contracts.ports import Authorizer
from dq.jobs.service import JobService


def create_jobs_router(
    *,
    get_service: Callable[[], JobService],
    get_principal: Callable[[], Principal],
    get_authorizer: Callable[[], Authorizer],
) -> APIRouter:
    """Create the ``/jobs`` FastAPI router with injected service, principal, and authorizer.

    Enforces RBAC via ``Authorizer`` and workspace isolation (jobs in another
    workspace or unknown jobs return 404).
    """
    router = APIRouter(prefix="/jobs", tags=["jobs"])

    @router.get("/{job_id}", response_model=JobInfo)
    def get_job(
        job_id: Id,
        service: Annotated[JobService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> JobInfo:
        """Poll the current status and progress of a job in the caller's workspace."""
        authorizer.require(principal, Permission.DATASET_READ)
        return service.get_for_workspace(job_id, principal.workspace_id)

    @router.post("/{job_id}/cancel", response_model=JobInfo)
    def cancel_job(
        job_id: Id,
        service: Annotated[JobService, Depends(get_service)],
        principal: Annotated[Principal, Depends(get_principal)],
        authorizer: Annotated[Authorizer, Depends(get_authorizer)],
    ) -> JobInfo:
        """Request cooperative cancellation for a job in the caller's workspace."""
        authorizer.require(principal, Permission.PROFILE_RUN)
        return service.cancel_for_workspace(job_id, principal.workspace_id)

    return router
