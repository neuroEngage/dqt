"""Pure pipeline state machines (T7.6).

Pipelines:
1. VersionCreatedPipeline: after "version created" -> assess_dataset -> snapshot_version
2. UploadPipeline: after upload -> register_dataset -> profile_dataset (optional)

Resuming after a failure at step N skips already-succeeded steps and restarts at step N.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from dq.contracts.enums import JobStatus
from dq.contracts.models import Id


class StepStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"


class PipelineStepState(BaseModel):
    """Immutable state of a single pipeline step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    step_name: str
    task_kind: str
    status: StepStatus = StepStatus.PENDING
    result_ref: str | None = None
    error_code: str | None = None
    error_message: str | None = None


class PipelineState(BaseModel):
    """Immutable state machine for a multi-step job pipeline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pipeline_kind: str
    steps: list[PipelineStepState]
    current_step_index: int = 0
    status: JobStatus = JobStatus.QUEUED
    context: dict[str, Any] = Field(default_factory=dict)


def create_version_created_pipeline(
    *,
    dataset_id: Id,
    version_id: Id,
    source_id: Id | None = None,
    parent_version_id: Id | None = None,
    workspace_id: Id | None = None,
) -> PipelineState:
    """Build the post-'version created' pipeline: assess -> snapshot."""
    ctx: dict[str, Any] = {
        "dataset_id": dataset_id,
        "version_id": version_id,
    }
    if source_id is not None:
        ctx["source_id"] = source_id
    if parent_version_id is not None:
        ctx["parent_version_id"] = parent_version_id
    if workspace_id is not None:
        ctx["workspace_id"] = workspace_id

    steps = [
        PipelineStepState(step_name="assess", task_kind="assess_dataset"),
        PipelineStepState(step_name="snapshot", task_kind="snapshot_version"),
    ]
    return PipelineState(
        pipeline_kind="version_created",
        steps=steps,
        current_step_index=0,
        status=JobStatus.QUEUED,
        context=ctx,
    )


def create_upload_pipeline(
    *,
    upload_id: Id,
    source_id: Id | None = None,
    workspace_id: Id | None = None,
    run_profile: bool = True,
) -> PipelineState:
    """Build the post-upload pipeline: register -> profile (optional)."""
    ctx: dict[str, Any] = {"upload_id": upload_id}
    if source_id is not None:
        ctx["source_id"] = source_id
    if workspace_id is not None:
        ctx["workspace_id"] = workspace_id

    profile_status = StepStatus.PENDING if run_profile else StepStatus.SKIPPED
    steps = [
        PipelineStepState(step_name="register", task_kind="register_dataset"),
        PipelineStepState(
            step_name="profile",
            task_kind="profile_dataset",
            status=profile_status,
        ),
    ]
    return PipelineState(
        pipeline_kind="upload",
        steps=steps,
        current_step_index=0,
        status=JobStatus.QUEUED,
        context=ctx,
    )


def next_pending_step_index(state: PipelineState) -> int | None:
    """Return the index of the first PENDING or RUNNING step, or None if all done."""
    for idx, step in enumerate(state.steps):
        if step.status in (StepStatus.PENDING, StepStatus.RUNNING):
            return idx
    return None


def mark_step_running(state: PipelineState, step_index: int) -> PipelineState:
    """Transition *step_index* to RUNNING."""
    steps = list(state.steps)
    steps[step_index] = steps[step_index].model_copy(
        update={"status": StepStatus.RUNNING, "error_code": None, "error_message": None}
    )
    return state.model_copy(
        update={
            "steps": steps,
            "current_step_index": step_index,
            "status": JobStatus.RUNNING,
        }
    )


def mark_step_succeeded(
    state: PipelineState,
    step_index: int,
    *,
    result_ref: str | None = None,
    context_updates: dict[str, Any] | None = None,
) -> PipelineState:
    """Transition *step_index* to SUCCEEDED and advance pipeline status if complete."""
    steps = list(state.steps)
    steps[step_index] = steps[step_index].model_copy(
        update={
            "status": StepStatus.SUCCEEDED,
            "result_ref": result_ref,
            "error_code": None,
            "error_message": None,
        }
    )
    new_ctx = dict(state.context)
    if context_updates:
        new_ctx.update(context_updates)

    all_done = all(s.status in (StepStatus.SUCCEEDED, StepStatus.SKIPPED) for s in steps)
    next_status = JobStatus.SUCCEEDED if all_done else JobStatus.RUNNING
    return state.model_copy(
        update={
            "steps": steps,
            "current_step_index": step_index + 1 if all_done else step_index,
            "status": next_status,
            "context": new_ctx,
        }
    )


def mark_step_failed(
    state: PipelineState,
    step_index: int,
    *,
    error_code: str,
    error_message: str,
) -> PipelineState:
    """Transition *step_index* and the overall pipeline to FAILED."""
    steps = list(state.steps)
    steps[step_index] = steps[step_index].model_copy(
        update={
            "status": StepStatus.FAILED,
            "error_code": error_code,
            "error_message": error_message,
        }
    )
    return state.model_copy(
        update={
            "steps": steps,
            "current_step_index": step_index,
            "status": JobStatus.FAILED,
        }
    )


def prepare_resume(state: PipelineState) -> PipelineState:
    """Reset any FAILED (or interrupted RUNNING) step to PENDING while preserving SUCCEEDED steps.

    Ensures resuming after failure at step 2 does not re-run step 1.
    """
    steps = [
        step.model_copy(
            update={"status": StepStatus.PENDING, "error_code": None, "error_message": None}
        )
        if step.status in (StepStatus.FAILED, StepStatus.RUNNING)
        else step
        for step in state.steps
    ]
    next_idx = next((i for i, s in enumerate(steps) if s.status == StepStatus.PENDING), len(steps))
    all_done = next_idx == len(steps)
    return state.model_copy(
        update={
            "steps": steps,
            "current_step_index": next_idx,
            "status": JobStatus.SUCCEEDED if all_done else JobStatus.QUEUED,
        }
    )
