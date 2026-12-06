# Defect 001: Cross-module API wiring gaps in `dq.api.wiring` and `dq.sources` / `dq.remediation`

**Reported by:** Team T10b (Integration and hardening)  
**Affected modules:** `dq.api` (`backend/src/dq/api/wiring.py`), `dq.sources`, `dq.remediation`, `dq.jobs`

## Summary

During T10.5 (tenant isolation) and T10.6 (vertical slice) end-to-end API testing against `create_app(..., use_fakes=True)`, two integration gaps were observed in `dq.api.wiring`:

1. **Dataset v1 registration & version recipe resolution across `sources` -> `remediation` -> `quality`:**
   - Calling `POST /api/v1/sources/datasets` creates a `DatasetRecord` in `SourcesRepository` with `current_version_id`, but does not call `RemediationService.register_initial_version(...)`. Consequently, `POST /api/v1/remediation/datasets/{dataset_id}/plans` returns `404 DatasetVersion not found` unless `register_initial_version` is invoked separately.
   - `AppContainer.resolve_dataset_ref` in `backend/src/dq/api/wiring.py` reads only `SourcesRepository` and does not attach the `Recipe` from `RemediationService.resolve_ref(...)`, nor does applying a `FixPlan` update `SourcesRepository.current_version_id`. As a result, re-assessing `v2` via `POST /api/v1/quality/assessments` evaluates `v1` data (`recipe=None`) instead of the remediated `v2` recipe.

2. **`InlineJobRunner` has no registered task handlers in `build_container`:**
   - `backend/src/dq/api/wiring.py` instantiates `InlineJobRunner(job_service)` without registering task handlers (such as `profile_dataset`). Calling `POST /api/v1/profiling/runs` submits a job that stays in `QUEUED` state without executing `ProfilingService.run_profile(...)`.

## Recommended Fix (for T7 / T8)

- Wire `SourcesService` dataset registration (or a composition-layer hook in `dq.api.wiring`) to register `v1` in `RemediationService`.
- Update `AppContainer.resolve_dataset_ref` to resolve `version_id` and its `Recipe` via `RemediationService.resolve_ref` when a version exists in remediation.
- Register the task wrappers (`profile_dataset`, `assess_dataset`, etc.) on `InlineJobRunner` in `build_container`.
