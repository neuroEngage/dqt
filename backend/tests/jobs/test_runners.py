"""Tests for InlineJobRunner, CeleryJobRunner, task wrappers, and idempotency (T7.1, T7.3, T7.4)."""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from pydantic import SecretStr

from dq.contracts.enums import ErrorCode, JobStatus
from dq.contracts.ports import JobRunner, ProgressReporter
from dq.jobs import (
    TASK_KINDS,
    CeleryJobRunner,
    InlineJobRunner,
    JobService,
    assess_dataset,
    generate_report,
    materialize_version,
    profile_dataset,
    snapshot_version,
    validate_job_payload,
)
from dq.platform.errors import AppError


@pytest.mark.unit
def test_inline_runner_sync_conformance_and_task_wrappers() -> None:
    runner = InlineJobRunner()
    assert isinstance(runner, JobRunner)

    calls: list[tuple[str, dict[str, Any]]] = []

    def make_handler(name: str):
        def _handler(payload: dict[str, Any], progress: ProgressReporter) -> str:
            progress.report(50.0, f"{name} halfway")
            calls.append((name, payload))
            return f"{name}:ref"

        return _handler

    for kind in TASK_KINDS:
        runner.register_handler(kind, make_handler(kind))

    j_prof = profile_dataset(
        runner, dataset_id="d1", version_id="v1", source_id="s1", idempotency_key="prof-1"
    )
    j_assess = assess_dataset(
        runner, dataset_id="d1", version_id="v1", source_id="s1", rule_ids=["r1"]
    )
    j_mat = materialize_version(
        runner, dataset_id="d1", plan_id="p1", base_version_id="v1", source_id="s1"
    )
    j_rep = generate_report(
        runner, assessment_id="a1", dataset_id="d1", version_id="v1", report_format="pdf"
    )
    j_snap = snapshot_version(
        runner, dataset_id="d1", version_id="v2", parent_version_id="v1", source_id="s1"
    )

    for jid in (j_prof, j_assess, j_mat, j_rep, j_snap):
        info = runner.get(jid)
        assert info.status == JobStatus.SUCCEEDED
        assert info.progress_pct == 100.0

    assert len(calls) == 5
    # Idempotency: same key returns existing job without re-running handler
    j_prof_dup = profile_dataset(
        runner, dataset_id="d1", version_id="v1", source_id="s1", idempotency_key="prof-1"
    )
    assert j_prof_dup == j_prof
    assert len(calls) == 5


@pytest.mark.unit
def test_inline_runner_threaded_and_cooperative_cancel() -> None:
    runner = InlineJobRunner(threaded=True)
    started = threading.Event()
    release = threading.Event()

    def _long_handler(payload: dict[str, Any], progress: ProgressReporter) -> str | None:
        _ = payload
        started.set()
        for step in range(20):
            if progress.cancelled():
                return None
            progress.report((step + 1) * 5.0, "working")
            release.wait(timeout=0.05)
        return "done"

    runner.register_handler("profile_dataset", _long_handler)
    job_id = profile_dataset(runner, dataset_id="d1", version_id="v1", source_id="s1")
    assert started.wait(timeout=2.0)

    runner.cancel(job_id)
    release.set()
    runner.join(job_id, timeout=2.0)

    info = runner.get(job_id)
    assert info.status == JobStatus.CANCELLED


@pytest.mark.unit
def test_celery_runner_always_eager(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DQ_BROKER_URL", "memory://")
    runner = CeleryJobRunner(task_always_eager=True)
    assert isinstance(runner, JobRunner)

    executed: list[str] = []

    def _handler(payload: dict[str, Any], progress: ProgressReporter) -> str:
        progress.report(75.0, "eager")
        executed.append(str(payload["dataset_id"]))
        return "snap:v1"

    runner.register_handler("snapshot_version", _handler)
    j1 = snapshot_version(runner, dataset_id="ds-9", version_id="v1", idempotency_key="cel-1")
    j2 = snapshot_version(runner, dataset_id="ds-9", version_id="v1", idempotency_key="cel-1")

    assert j1 == j2
    assert executed == ["ds-9"]
    info = runner.get(j1)
    assert info.status == JobStatus.SUCCEEDED
    assert info.result_ref == "snap:v1"


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_payload",
    [
        {"password": "secret"},
        {"api_key": "abc"},
        {"nested": {"access_token": "tok"}},
        {"conn": "postgresql://user:pass@localhost:5432/db"},
        {"key": SecretStr("hidden")},
    ],
)
def test_payload_rejects_secrets(bad_payload: dict[str, Any]) -> None:
    service = JobService()
    with pytest.raises(AppError) as exc_info:
        service.submit("profile_dataset", bad_payload)
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    with pytest.raises(AppError):
        validate_job_payload(bad_payload)


@pytest.mark.unit
def test_cancel_queued_job_immediately_cancels() -> None:
    service = JobService()
    job_id, created = service.submit("assess_dataset", {"dataset_id": "d1"})
    assert created is True
    cancelled = service.cancel(job_id)
    assert cancelled.status == JobStatus.CANCELLED
    # Cancelling again is idempotent
    assert service.cancel(job_id).status == JobStatus.CANCELLED
    # Execute on already-cancelled job stays CANCELLED
    assert service.execute(job_id).status == JobStatus.CANCELLED


@pytest.mark.unit
def test_inline_runner_join_missing_is_noop() -> None:
    runner = InlineJobRunner(threaded=False)
    runner.join("nonexistent")
    time.sleep(0)
