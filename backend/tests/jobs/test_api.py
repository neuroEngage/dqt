"""Tests for FastAPI polling endpoints and workspace isolation (T7.8)."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from dq.contracts.enums import JobStatus, Role
from dq.contracts.models import Principal
from dq.jobs import JobService, create_jobs_router
from dq.platform.errors import AppError
from dq.testing.fakes import FakeAuthorizer


def _build_test_app(
    service: JobService,
    current_principal: dict[str, Principal],
) -> FastAPI:
    app = FastAPI()

    @app.exception_handler(AppError)
    async def _app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    router = create_jobs_router(
        get_service=lambda: service,
        get_principal=lambda: current_principal["p"],
        get_authorizer=FakeAuthorizer,
    )
    app.include_router(router)
    return app


@pytest.mark.unit
def test_api_poll_cancel_and_workspace_isolation() -> None:
    service = JobService()
    job_ws1, _ = service.submit(
        "profile_dataset",
        {"dataset_id": "d1"},
        workspace_id="ws-1",
    )
    job_ws2, _ = service.submit(
        "profile_dataset",
        {"dataset_id": "d2"},
        workspace_id="ws-2",
    )

    analyst_ws1 = Principal(
        user_id="u1",
        email="a@ws1.test",
        workspace_id="ws-1",
        roles=[Role.ANALYST],
    )
    viewer_ws1 = Principal(
        user_id="u2",
        email="v@ws1.test",
        workspace_id="ws-1",
        roles=[Role.VIEWER],
    )
    state = {"p": analyst_ws1}
    client = TestClient(_build_test_app(service, state))

    # Same workspace poll -> 200
    resp = client.get(f"/jobs/{job_ws1}")
    assert resp.status_code == 200
    assert resp.json()["job_id"] == job_ws1
    assert resp.json()["status"] == JobStatus.QUEUED.value

    # Other workspace or unknown job -> 404 (never 403)
    assert client.get(f"/jobs/{job_ws2}").status_code == 404
    assert client.get("/jobs/does-not-exist").status_code == 404
    assert client.post(f"/jobs/{job_ws2}/cancel").status_code == 404

    # Viewer can poll (DATASET_READ), cannot cancel (PROFILE_RUN) -> 403
    state["p"] = viewer_ws1
    assert client.get(f"/jobs/{job_ws1}").status_code == 200
    assert client.post(f"/jobs/{job_ws1}/cancel").status_code == 403

    # Analyst can cancel -> 200 and status becomes CANCELLED
    state["p"] = analyst_ws1
    cancel_resp = client.post(f"/jobs/{job_ws1}/cancel")
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["status"] == JobStatus.CANCELLED.value
