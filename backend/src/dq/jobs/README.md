# `dq.jobs` — Jobs and Orchestration (Team T7)

## Purpose
Provides background job execution, monotonic progress reporting, cooperative cancellation,
per-source concurrency limiting, idempotency, transient-only retries with capped exponential
backoff, multi-step resumable pipelines, and polling-only HTTP endpoints.

## Public API (`dq.jobs`)
- **Runners (`JobRunner` port)**: `InlineJobRunner` (synchronous or threaded; default for dev/tests),
  `CeleryJobRunner` (reads `DQ_BROKER_URL` from env; supports `task_always_eager=True`).
- **Repository & Models**: `JobRecord` (ORM table `jobs`), `JobEntry`, `JobRepository`,
  `InMemoryJobRepository`, `SqlJobRepository`.
- **Service & Progress**: `JobService`, `JobProgressReporter`, `JobHandler`.
- **Concurrency Limiting**: `ConcurrencyLimiter` port, `InMemoryConcurrencyLimiter`,
  `PostgresAdvisoryLimiter`, `DEFAULT_MAX_PARALLEL_PER_SOURCE` (`3`).
- **Task Wrappers (IDs-only payloads)**: `profile_dataset`, `assess_dataset`,
  `materialize_version`, `generate_report`, `snapshot_version`, `TASK_KINDS`,
  `validate_job_payload`.
- **Pipelines (resumable state machines)**: `PipelineState`, `PipelineStepState`, `StepStatus`,
  `create_version_created_pipeline` (`assess -> snapshot`),
  `create_upload_pipeline` (`register -> profile [optional]`), `prepare_resume`.
- **Retry Policy**: `RetryPolicy`, `is_transient_error`.
- **HTTP Router**: `create_jobs_router` (`GET /jobs/{job_id}`, `POST /jobs/{job_id}/cancel`).

## Decisions
1. **Payload secret guard**: `validate_job_payload` rejects sensitive key names (e.g. `password`,
   `secret`, `token`, `api_key`, `dsn`, `broker_url`), `SecretStr` instances, and URLs with
   embedded `user:pass@` credentials with `AppError(VALIDATION_ERROR)` before any job is persisted.
2. **Concurrency overflow behaviour**: When `ConcurrencyLimiter.acquire` returns `False` for a
   `source_id` (default max 3 parallel jobs per source), the job remains `QUEUED` and is
   automatically dispatched when an active job on that source finishes and releases its slot.
3. **Worker-killed-mid-run detection**: `JobService.reap_stale_jobs(stale_after_s=...)` marks
   `RUNNING` jobs whose `heartbeat_at` (or `started_at`) is older than the cutoff as `FAILED`
   (`ErrorCode.INTERNAL`) and releases any held concurrency slot.
4. **Permissions on polling endpoints**: `GET /jobs/{job_id}` requires `Permission.DATASET_READ`
   (allowing all workspace roles including `VIEWER` to poll), and `POST /jobs/{job_id}/cancel`
   requires `Permission.PROFILE_RUN`. Cross-workspace or unknown `job_id` returns `404`
   (`ErrorCode.NOT_FOUND`), never `403`.
5. **Retry classification**: Only transient errors (`ConnectionResetError`, `TimeoutError`,
   deadlocks, `CONNECTION_TIMEOUT`, `HOST_UNREACHABLE`, `QUERY_TIMEOUT`) are retried with
   capped exponential backoff; validation, permission, and state-transition errors fail
   immediately on attempt 1.
