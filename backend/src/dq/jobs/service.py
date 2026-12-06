"""Job orchestration service: lifecycle, progress, retries, concurrency, and pipelines."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

from dq.contracts.enums import ErrorCode, JobStatus
from dq.contracts.models import Id, JobInfo
from dq.contracts.ports import Clock, ProgressReporter
from dq.jobs.adapters.limiter import (
    DEFAULT_MAX_PARALLEL_PER_SOURCE,
    ConcurrencyLimiter,
    InMemoryConcurrencyLimiter,
)
from dq.jobs.domain.payload import validate_job_payload
from dq.jobs.domain.pipelines import (
    PipelineState,
    mark_step_failed,
    mark_step_running,
    mark_step_succeeded,
    next_pending_step_index,
    prepare_resume,
)
from dq.jobs.domain.retry import RetryPolicy
from dq.jobs.repo import InMemoryJobRepository, JobEntry, JobRepository, compute_stale_cutoff
from dq.platform.clock import SystemClock
from dq.platform.errors import AppError, not_found, validation_error
from dq.platform.ids import new_id
from dq.platform.logging import bind_job_id, get_logger

JobHandler = Callable[[dict[str, Any], ProgressReporter], str | None]

_LOG = get_logger("dq.jobs")


class JobTimeoutError(AppError):
    """Raised internally when a job exceeds its soft or hard time limit."""

    def __init__(self, message: str = "Job exceeded time limit") -> None:
        super().__init__(ErrorCode.QUERY_TIMEOUT, message)


class JobProgressReporter:
    """Cooperative ProgressReporter backed by a JobRepository and Clock."""

    def __init__(self, job_id: Id, repo: JobRepository, clock: Clock) -> None:
        self._job_id = job_id
        self._repo = repo
        self._clock = clock
        self._timed_out = False

    @property
    def timed_out(self) -> bool:
        """Return True if soft or hard time limit was exceeded."""
        return self._timed_out

    def report(self, pct: float, message: str = "") -> None:
        """Monotonically advance progress and refresh heartbeat."""
        self._repo.update_progress(
            self._job_id,
            pct,
            message,
            heartbeat_at=self._clock.now(),
        )

    def cancelled(self) -> bool:
        """Return True if cancellation was requested or time limit was exceeded."""
        entry = self._repo.get(self._job_id)
        if entry.cancel_requested or entry.status == JobStatus.CANCELLED:
            return True
        if entry.started_at is not None:
            elapsed = (self._clock.now() - entry.started_at).total_seconds()
            if entry.hard_timeout_s is not None and elapsed >= entry.hard_timeout_s:
                self._timed_out = True
                return True
            if entry.soft_timeout_s is not None and elapsed >= entry.soft_timeout_s:
                self._timed_out = True
                return True
        return False


class JobService:
    """Central coordinator for job submission, execution, retries, and pipelines."""

    def __init__(
        self,
        repo: JobRepository | None = None,
        limiter: ConcurrencyLimiter | None = None,
        retry_policy: RetryPolicy | None = None,
        clock: Clock | None = None,
        *,
        max_parallel_per_source: int = DEFAULT_MAX_PARALLEL_PER_SOURCE,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.repo: JobRepository = repo or InMemoryJobRepository()
        self.limiter: ConcurrencyLimiter = limiter or InMemoryConcurrencyLimiter()
        self.retry_policy: RetryPolicy = retry_policy or RetryPolicy()
        self.clock: Clock = clock or SystemClock()
        self.max_parallel_per_source = max_parallel_per_source
        self._sleep = sleep_fn
        self._handlers: dict[str, JobHandler] = {}

    def register_handler(self, kind: str, fn: JobHandler) -> None:
        """Register an execution handler for a job *kind*."""
        self._handlers[kind] = fn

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
        pipeline_state: PipelineState | None = None,
    ) -> tuple[Id, bool]:
        """Validate payload, enforce idempotency, and persist a QUEUED job.

        Returns ``(job_id, created)``. When ``created`` is False, an existing job
        with the same ``idempotency_key`` was returned.
        """
        validate_job_payload(payload)
        if idempotency_key is not None:
            existing = self.repo.get_by_idempotency_key(idempotency_key)
            if existing is not None:
                return existing.job_id, False

        job_id = new_id()
        total_steps = len(pipeline_state.steps) if pipeline_state is not None else 0
        entry = JobEntry(
            job_id=job_id,
            workspace_id=workspace_id,
            kind=kind,
            status=JobStatus.QUEUED,
            payload=dict(payload),
            source_id=source_id,
            idempotency_key=idempotency_key,
            soft_timeout_s=soft_timeout_s,
            hard_timeout_s=hard_timeout_s,
            total_steps=total_steps,
            pipeline_state=pipeline_state,
        )
        stored, created = self.repo.create(entry)
        return stored.job_id, created

    def get(self, job_id: Id) -> JobInfo:
        """Return public JobInfo for *job_id*, or raise NOT_FOUND."""
        return self.repo.get(job_id).to_info()

    def get_for_workspace(self, job_id: Id, workspace_id: Id | None) -> JobInfo:
        """Return JobInfo only if the job belongs to *workspace_id*, else raise 404."""
        entry = self.repo.get(job_id)
        if workspace_id is not None and entry.workspace_id != workspace_id:
            raise not_found("job", job_id)
        if workspace_id is None and entry.workspace_id is not None:
            raise not_found("job", job_id)
        return entry.to_info()

    def cancel(self, job_id: Id) -> JobInfo:
        """Request cooperative cancellation for a QUEUED or RUNNING job."""
        entry = self.repo.get(job_id)
        if entry.status == JobStatus.QUEUED:
            updated = self.repo.update(
                job_id,
                status=JobStatus.CANCELLED,
                cancel_requested=True,
                finished_at=self.clock.now(),
            )
            return updated.to_info()
        if entry.status == JobStatus.RUNNING:
            updated = self.repo.update(job_id, cancel_requested=True)
            return updated.to_info()
        return entry.to_info()

    def cancel_for_workspace(self, job_id: Id, workspace_id: Id | None) -> JobInfo:
        """Cancel a job only if it belongs to *workspace_id*, else raise 404."""
        entry = self.repo.get(job_id)
        if workspace_id is not None and entry.workspace_id != workspace_id:
            raise not_found("job", job_id)
        if workspace_id is None and entry.workspace_id is not None:
            raise not_found("job", job_id)
        return self.cancel(job_id)

    def execute(self, job_id: Id) -> JobInfo:
        """Execute a job with concurrency limiting, retries, timeouts, and cancellation."""
        entry = self.repo.get(job_id)
        if entry.status == JobStatus.CANCELLED or entry.cancel_requested:
            return self.repo.update(
                job_id,
                status=JobStatus.CANCELLED,
                finished_at=self.clock.now(),
            ).to_info()

        if entry.pipeline_state is not None:
            return self._execute_pipeline_job(entry)

        handler = self._handlers.get(entry.kind)
        if handler is None:
            return entry.to_info()

        if entry.source_id is not None and not self.limiter.acquire(
            entry.source_id, job_id, limit=self.max_parallel_per_source
        ):
            return self.repo.update(
                job_id,
                message="Waiting for source concurrency slot",
            ).to_info()

        bind_job_id(job_id)
        try:
            now = self.clock.now()
            self.repo.update(
                job_id,
                status=JobStatus.RUNNING,
                started_at=now,
                heartbeat_at=now,
            )
            reporter = JobProgressReporter(job_id, self.repo, self.clock)
            return self._run_with_retries(job_id, entry, handler, reporter)
        finally:
            bind_job_id(None)
            if entry.source_id is not None:
                self.limiter.release(entry.source_id, job_id)
                self._dispatch_next_queued(entry.source_id)

    def _run_with_retries(
        self,
        job_id: Id,
        entry: JobEntry,
        handler: JobHandler,
        reporter: JobProgressReporter,
    ) -> JobInfo:
        attempt = entry.attempts
        while True:
            attempt += 1
            self.repo.update(job_id, attempts=attempt, heartbeat_at=self.clock.now())
            try:
                result_ref = self._invoke_with_hard_limit(
                    handler, entry.payload, reporter, entry.hard_timeout_s
                )
            except JobTimeoutError as exc:
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=exc.code.value,
                    error_message=exc.message,
                    message=exc.message,
                    finished_at=self.clock.now(),
                ).to_info()
            except AppError as exc:
                if self.retry_policy.should_retry(exc, attempt) and not reporter.cancelled():
                    delay = self.retry_policy.delay_for_attempt(attempt)
                    _LOG.warning("job.retry", job_id=job_id, attempt=attempt, delay_s=delay)
                    self._sleep(delay)
                    continue
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=exc.code.value,
                    error_message=exc.message,
                    message=exc.message,
                    finished_at=self.clock.now(),
                ).to_info()
            except Exception as exc:
                if self.retry_policy.should_retry(exc, attempt) and not reporter.cancelled():
                    delay = self.retry_policy.delay_for_attempt(attempt)
                    _LOG.warning("job.retry", job_id=job_id, attempt=attempt, delay_s=delay)
                    self._sleep(delay)
                    continue
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=ErrorCode.INTERNAL.value,
                    error_message=str(exc),
                    message=str(exc),
                    finished_at=self.clock.now(),
                ).to_info()

            if reporter.timed_out:
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=ErrorCode.QUERY_TIMEOUT.value,
                    error_message="Job exceeded time limit",
                    message="Job exceeded time limit",
                    finished_at=self.clock.now(),
                ).to_info()

            if reporter.cancelled():
                return self.repo.update(
                    job_id,
                    status=JobStatus.CANCELLED,
                    finished_at=self.clock.now(),
                ).to_info()

            return self.repo.update(
                job_id,
                status=JobStatus.SUCCEEDED,
                progress_pct=100.0,
                result_ref=result_ref,
                finished_at=self.clock.now(),
            ).to_info()

    def _invoke_with_hard_limit(
        self,
        handler: JobHandler,
        payload: dict[str, Any],
        reporter: JobProgressReporter,
        hard_timeout_s: float | None,
    ) -> str | None:
        if hard_timeout_s is None:
            return handler(payload, reporter)

        result_box: list[str | None] = []
        error_box: list[BaseException] = []

        def _target() -> None:
            try:
                result_box.append(handler(payload, reporter))
            except BaseException as exc:
                error_box.append(exc)

        worker = threading.Thread(target=_target, daemon=True)
        worker.start()
        worker.join(timeout=hard_timeout_s)
        if worker.is_alive():
            raise JobTimeoutError("Job exceeded hard time limit")
        if error_box:
            raise error_box[0]
        return result_box[0] if result_box else None

    def _dispatch_next_queued(self, source_id: Id) -> None:
        queued = self.repo.list_queued(source_id=source_id)
        for next_job in queued:
            if self.limiter.active_count(source_id) >= self.max_parallel_per_source:
                break
            self.execute(next_job.job_id)

    def reap_stale_jobs(self, *, stale_after_s: float = 300.0) -> list[Id]:
        """Mark RUNNING jobs whose heartbeat is older than *stale_after_s* as FAILED.

        Models worker-killed-mid-run detection.
        """
        cutoff = compute_stale_cutoff(self.clock.now(), stale_after_s)
        stale = self.repo.list_stale_running(cutoff=cutoff)
        reaped: list[Id] = []
        for entry in stale:
            self.repo.update(
                entry.job_id,
                status=JobStatus.FAILED,
                error_code=ErrorCode.INTERNAL.value,
                error_message="Worker timed out or was killed mid-run",
                message="Worker timed out or was killed mid-run",
                finished_at=self.clock.now(),
            )
            if entry.source_id is not None:
                self.limiter.release(entry.source_id, entry.job_id)
            reaped.append(entry.job_id)
        return reaped

    # -------------------------------------------------------------- pipelines
    def submit_pipeline(
        self,
        state: PipelineState,
        *,
        idempotency_key: str | None = None,
    ) -> Id:
        """Submit a multi-step pipeline job and execute it."""
        source_id = state.context.get("source_id")
        workspace_id = state.context.get("workspace_id")
        job_id, created = self.submit(
            f"pipeline:{state.pipeline_kind}",
            dict(state.context),
            source_id=source_id,
            idempotency_key=idempotency_key,
            workspace_id=workspace_id,
            pipeline_state=state,
        )
        if created:
            self.execute(job_id)
        return job_id

    def resume_pipeline(self, job_id: Id) -> JobInfo:
        """Resume a failed pipeline from the failed step without redoing succeeded steps."""
        entry = self.repo.get(job_id)
        if entry.pipeline_state is None:
            raise validation_error("Job is not a pipeline", {"job_id": job_id})
        resumed_state = prepare_resume(entry.pipeline_state)
        self.repo.update(
            job_id,
            status=resumed_state.status,
            pipeline_state=resumed_state,
            error_code=None,
            error_message=None,
            finished_at=None,
        )
        return self.execute(job_id)

    def _execute_pipeline_job(self, entry: JobEntry) -> JobInfo:
        state = entry.pipeline_state
        if state is None:
            raise RuntimeError(f"Pipeline job {entry.job_id} missing pipeline_state")
        job_id = entry.job_id
        total = len(state.steps)
        now = self.clock.now()
        self.repo.update(
            job_id,
            status=JobStatus.RUNNING,
            started_at=entry.started_at or now,
            heartbeat_at=now,
            total_steps=total,
        )
        reporter = JobProgressReporter(job_id, self.repo, self.clock)

        while True:
            idx = next_pending_step_index(state)
            if idx is None:
                return self.repo.update(
                    job_id,
                    status=JobStatus.SUCCEEDED,
                    progress_pct=100.0,
                    current_step=total,
                    pipeline_state=state,
                    finished_at=self.clock.now(),
                ).to_info()

            if reporter.cancelled():
                return self.repo.update(
                    job_id,
                    status=JobStatus.CANCELLED,
                    pipeline_state=state,
                    finished_at=self.clock.now(),
                ).to_info()

            step = state.steps[idx]
            handler = self._handlers.get(step.task_kind)
            if handler is None:
                err_msg = f"No handler registered for pipeline step '{step.task_kind}'"
                state = mark_step_failed(
                    state,
                    idx,
                    error_code=ErrorCode.INTERNAL.value,
                    error_message=err_msg,
                )
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    current_step=idx + 1,
                    error_code=ErrorCode.INTERNAL.value,
                    error_message=err_msg,
                    message=err_msg,
                    pipeline_state=state,
                    finished_at=self.clock.now(),
                ).to_info()

            state = mark_step_running(state, idx)
            self.repo.update(
                job_id,
                current_step=idx + 1,
                pipeline_state=state,
                message=f"Running step {step.step_name}",
                heartbeat_at=self.clock.now(),
            )
            try:
                result_ref = handler(dict(state.context), reporter)
            except AppError as exc:
                state = mark_step_failed(
                    state,
                    idx,
                    error_code=exc.code.value,
                    error_message=exc.message,
                )
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=exc.code.value,
                    error_message=exc.message,
                    message=exc.message,
                    pipeline_state=state,
                    finished_at=self.clock.now(),
                ).to_info()
            except Exception as exc:
                state = mark_step_failed(
                    state,
                    idx,
                    error_code=ErrorCode.INTERNAL.value,
                    error_message=str(exc),
                )
                return self.repo.update(
                    job_id,
                    status=JobStatus.FAILED,
                    error_code=ErrorCode.INTERNAL.value,
                    error_message=str(exc),
                    message=str(exc),
                    pipeline_state=state,
                    finished_at=self.clock.now(),
                ).to_info()

            updates = {"last_result_ref": result_ref} if result_ref is not None else None
            state = mark_step_succeeded(state, idx, result_ref=result_ref, context_updates=updates)
            pct = 100.0 * (idx + 1) / max(1, total)
            self.repo.update(
                job_id,
                progress_pct=pct,
                result_ref=result_ref,
                pipeline_state=state,
                heartbeat_at=self.clock.now(),
            )
