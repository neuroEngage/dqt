"""Typed task wrappers for the 5 background job kinds (T7.3).

All payloads carry IDs (and safe scalar options) only — never secrets or credentials.
"""

from __future__ import annotations

from typing import Any

from dq.contracts.models import Id
from dq.contracts.ports import JobRunner
from dq.jobs.domain.payload import validate_job_payload

TASK_KINDS: tuple[str, ...] = (
    "profile_dataset",
    "assess_dataset",
    "materialize_version",
    "generate_report",
    "snapshot_version",
)


def profile_dataset(
    runner: JobRunner,
    *,
    dataset_id: Id,
    version_id: Id,
    source_id: Id,
    idempotency_key: str | None = None,
) -> Id:
    """Enqueue a ``profile_dataset`` job carrying IDs only."""
    payload: dict[str, Any] = {
        "dataset_id": dataset_id,
        "version_id": version_id,
        "source_id": source_id,
    }
    validate_job_payload(payload)
    return runner.submit(
        "profile_dataset",
        payload,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )


def assess_dataset(
    runner: JobRunner,
    *,
    dataset_id: Id,
    version_id: Id,
    source_id: Id | None = None,
    rule_ids: list[Id] | None = None,
    idempotency_key: str | None = None,
) -> Id:
    """Enqueue an ``assess_dataset`` job carrying IDs only."""
    payload: dict[str, Any] = {
        "dataset_id": dataset_id,
        "version_id": version_id,
    }
    if source_id is not None:
        payload["source_id"] = source_id
    if rule_ids is not None:
        payload["rule_ids"] = list(rule_ids)
    validate_job_payload(payload)
    return runner.submit(
        "assess_dataset",
        payload,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )


def materialize_version(
    runner: JobRunner,
    *,
    dataset_id: Id,
    plan_id: Id,
    base_version_id: Id,
    source_id: Id | None = None,
    idempotency_key: str | None = None,
) -> Id:
    """Enqueue a ``materialize_version`` job carrying IDs only."""
    payload: dict[str, Any] = {
        "dataset_id": dataset_id,
        "plan_id": plan_id,
        "base_version_id": base_version_id,
    }
    if source_id is not None:
        payload["source_id"] = source_id
    validate_job_payload(payload)
    return runner.submit(
        "materialize_version",
        payload,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )


def generate_report(
    runner: JobRunner,
    *,
    assessment_id: Id,
    dataset_id: Id,
    version_id: Id,
    report_format: str = "html",
    idempotency_key: str | None = None,
) -> Id:
    """Enqueue a ``generate_report`` job carrying IDs and output format only."""
    payload: dict[str, Any] = {
        "assessment_id": assessment_id,
        "dataset_id": dataset_id,
        "version_id": version_id,
        "report_format": report_format,
    }
    validate_job_payload(payload)
    return runner.submit(
        "generate_report",
        payload,
        source_id=None,
        idempotency_key=idempotency_key,
    )


def snapshot_version(
    runner: JobRunner,
    *,
    dataset_id: Id,
    version_id: Id,
    parent_version_id: Id | None = None,
    source_id: Id | None = None,
    idempotency_key: str | None = None,
) -> Id:
    """Enqueue a ``snapshot_version`` job carrying IDs only."""
    payload: dict[str, Any] = {
        "dataset_id": dataset_id,
        "version_id": version_id,
    }
    if parent_version_id is not None:
        payload["parent_version_id"] = parent_version_id
    if source_id is not None:
        payload["source_id"] = source_id
    validate_job_payload(payload)
    return runner.submit(
        "snapshot_version",
        payload,
        source_id=source_id,
        idempotency_key=idempotency_key,
    )
