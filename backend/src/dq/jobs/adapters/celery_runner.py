"""CeleryJobRunner: Celery-backed JobRunner adapter (broker URL from env)."""

from __future__ import annotations

import os
from typing import Any

from celery import Celery  # type: ignore[import-untyped]

from dq.contracts.models import Id, JobInfo
from dq.jobs.service import JobHandler, JobService


class CeleryJobRunner:
    """JobRunner adapter backed by Celery.

    Reads the broker URL from ``DQ_BROKER_URL`` when *broker_url* is omitted.
    Supports ``task_always_eager=True`` for unit tests without a running broker.
    """

    def __init__(
        self,
        service: JobService | None = None,
        *,
        broker_url: str | None = None,
        task_always_eager: bool = False,
        app_name: str = "dq.jobs",
    ) -> None:
        self.service = service or JobService()
        resolved_broker = broker_url or os.environ.get("DQ_BROKER_URL", "memory://")
        self.app = Celery(app_name, broker=resolved_broker)
        self.app.conf.update(
            task_always_eager=task_always_eager,
            task_eager_propagates=True,
            task_serializer="json",
            accept_content=["json"],
            result_serializer="json",
        )
        self._task_always_eager = task_always_eager
        self._task_ids: dict[Id, str] = {}

        runner_service = self.service

        def _execute_dq_job(job_id: str) -> str:
            info = runner_service.execute(job_id)
            return info.status.value

        self._celery_task = self.app.task(name="dq.jobs.execute")(_execute_dq_job)

    def register_handler(self, kind: str, fn: JobHandler) -> None:
        """Register a handler on the underlying JobService."""
        self.service.register_handler(kind, fn)

    def submit(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        source_id: Id | None = None,
        idempotency_key: str | None = None,
        workspace_id: Id | None = None,
        soft_timeout_s: float | None = None,
        hard_timeout_s: float | None = None,
    ) -> Id:
        """Submit a job and enqueue it on Celery."""
        job_id, created = self.service.submit(
            kind,
            payload,
            source_id=source_id,
            idempotency_key=idempotency_key,
            workspace_id=workspace_id,
            soft_timeout_s=soft_timeout_s,
            hard_timeout_s=hard_timeout_s,
        )
        if not created:
            return job_id

        async_result = self._celery_task.delay(job_id)
        if getattr(async_result, "id", None) is not None:
            self._task_ids[job_id] = str(async_result.id)
        return job_id

    def get(self, job_id: Id) -> JobInfo:
        """Return current JobInfo."""
        return self.service.get(job_id)

    def cancel(self, job_id: Id) -> None:
        """Request cooperative cancellation (and revoke Celery task when non-eager)."""
        self.service.cancel(job_id)
        task_id = self._task_ids.get(job_id)
        if task_id is not None and not self._task_always_eager:
            self.app.control.revoke(task_id, terminate=False)
