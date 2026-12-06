"""InlineJobRunner: synchronous or thread-backed JobRunner for dev and tests."""

from __future__ import annotations

import threading
from typing import Any

from dq.contracts.models import Id, JobInfo
from dq.jobs.service import JobHandler, JobService


class InlineJobRunner:
    """JobRunner executing jobs synchronously (default) or on a background thread."""

    def __init__(
        self,
        service: JobService | None = None,
        *,
        threaded: bool = False,
    ) -> None:
        self.service = service or JobService()
        self.threaded = threaded
        self._threads: dict[Id, threading.Thread] = {}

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
        """Submit a job and execute it inline (or in a daemon thread when threaded=True)."""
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

        if self.threaded:
            thread = threading.Thread(
                target=self.service.execute,
                args=(job_id,),
                daemon=True,
                name=f"dq-job-{job_id[:8]}",
            )
            self._threads[job_id] = thread
            thread.start()
        else:
            self.service.execute(job_id)
        return job_id

    def get(self, job_id: Id) -> JobInfo:
        """Return current JobInfo."""
        return self.service.get(job_id)

    def cancel(self, job_id: Id) -> None:
        """Request cooperative cancellation for *job_id*."""
        self.service.cancel(job_id)

    def join(self, job_id: Id, timeout: float | None = 5.0) -> None:
        """Wait for a threaded job to finish (test/helper utility)."""
        thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout=timeout)
