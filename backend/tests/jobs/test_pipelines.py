"""Tests for pipeline state machines and step-2 resume (T7.6)."""

from __future__ import annotations

from typing import Any

import pytest

from dq.contracts.enums import ErrorCode, JobStatus
from dq.contracts.ports import ProgressReporter
from dq.jobs import (
    JobService,
    StepStatus,
    create_upload_pipeline,
    create_version_created_pipeline,
)
from dq.platform.errors import AppError


@pytest.mark.unit
def test_version_created_pipeline_success_and_resume_from_step2() -> None:
    service = JobService()
    step_calls: list[str] = []
    fail_snapshot = True

    def _assess(payload: dict[str, Any], progress: ProgressReporter) -> str:
        progress.report(50.0, "assessed")
        step_calls.append(f"assess:{payload['version_id']}")
        return "assessment:a1"

    def _snapshot(payload: dict[str, Any], progress: ProgressReporter) -> str:
        step_calls.append(f"snapshot:{payload['version_id']}")
        if fail_snapshot:
            raise AppError(ErrorCode.CONNECTION_TIMEOUT, "snapshot timeout")
        progress.report(100.0, "snapshotted")
        return "snapshot:s1"

    service.register_handler("assess_dataset", _assess)
    service.register_handler("snapshot_version", _snapshot)

    pipeline = create_version_created_pipeline(
        dataset_id="d1",
        version_id="v2",
        source_id="src1",
        parent_version_id="v1",
        workspace_id="ws1",
    )
    job_id = service.submit_pipeline(pipeline, idempotency_key="vc-d1-v2")

    failed_info = service.get(job_id)
    assert failed_info.status == JobStatus.FAILED
    assert failed_info.error_code == ErrorCode.CONNECTION_TIMEOUT.value
    assert step_calls == ["assess:v2", "snapshot:v2"]

    entry = service.repo.get(job_id)
    assert entry.pipeline_state is not None
    assert entry.pipeline_state.steps[0].status == StepStatus.SUCCEEDED
    assert entry.pipeline_state.steps[1].status == StepStatus.FAILED

    # Fix snapshot and resume -> step 1 (assess) MUST NOT run again
    fail_snapshot = False
    resumed_info = service.resume_pipeline(job_id)
    assert resumed_info.status == JobStatus.SUCCEEDED
    assert resumed_info.progress_pct == 100.0
    assert resumed_info.result_ref == "snapshot:s1"
    assert step_calls == ["assess:v2", "snapshot:v2", "snapshot:v2"]


@pytest.mark.unit
def test_upload_pipeline_with_and_without_profile() -> None:
    service = JobService()
    calls: list[str] = []

    service.register_handler(
        "register_dataset",
        lambda p, _pr: calls.append(f"register:{p['upload_id']}") or "dataset:d1",
    )
    service.register_handler(
        "profile_dataset",
        lambda p, _pr: calls.append(f"profile:{p['upload_id']}") or "profile:p1",
    )

    p_no_prof = create_upload_pipeline(upload_id="u1", run_profile=False)
    j1 = service.submit_pipeline(p_no_prof)
    assert service.get(j1).status == JobStatus.SUCCEEDED
    assert calls == ["register:u1"]

    p_with_prof = create_upload_pipeline(upload_id="u2", run_profile=True)
    j2 = service.submit_pipeline(p_with_prof)
    assert service.get(j2).status == JobStatus.SUCCEEDED
    assert calls == ["register:u1", "register:u2", "profile:u2"]
