"""Profiling orchestration service."""

from __future__ import annotations

from dq.contracts.enums import ErrorCode, Permission, SourceKind
from dq.contracts.models import (
    ColumnProfile,
    DatasetRef,
    Id,
    Principal,
    SamplingPolicy,
)
from dq.contracts.ports import Authorizer, Clock, JobRunner, ProfileEngine, ProgressReporter
from dq.platform.clock import SystemClock
from dq.platform.errors import AppError, not_found, validation_error
from dq.platform.ids import new_id
from dq.profiling.adapters.repo import ProfileRepository, ProfileRunRecord
from dq.profiling.domain.stats import (
    ProfileDelta,
    ProfilingConfig,
    compute_profile_deltas,
)


class _NoOpProgressReporter:
    """Default ProgressReporter when no job progress sink is attached."""

    def report(self, pct: float, message: str = "") -> None:
        _ = (pct, message)

    def cancelled(self) -> bool:
        return False


def make_cache_key(version_id: Id, config: ProfilingConfig) -> str:
    """Build deterministic cache key from version_id and config_hash."""
    return f"{version_id}:{config.config_hash()}"


class ProfilingService:
    """Coordinates profiling runs, caching, deltas, cancellation, and authorization."""

    def __init__(
        self,
        repo: ProfileRepository,
        engines: dict[SourceKind, ProfileEngine],
        authorizer: Authorizer,
        *,
        clock: Clock | None = None,
        job_runner: JobRunner | None = None,
    ) -> None:
        self._repo = repo
        self._engines = engines
        self._authorizer = authorizer
        self._clock = clock or SystemClock()
        self._job_runner = job_runner

    def start_run(
        self,
        principal: Principal,
        ref: DatasetRef,
        *,
        columns: list[str] | None = None,
        sampling: SamplingPolicy | None = None,
        config: ProfilingConfig | None = None,
        force: bool = False,
    ) -> Id:
        """Authorize and enqueue (or run synchronously if no JobRunner) a profile run."""
        self._authorizer.require(principal, Permission.PROFILE_RUN, environment=ref.environment)
        workspace_id = self._require_workspace(principal)
        cfg = config or ProfilingConfig()
        c_key = make_cache_key(ref.version_id, cfg)

        if self._job_runner is not None:
            payload = {
                "workspace_id": workspace_id,
                "dataset_id": ref.dataset_id,
                "version_id": ref.version_id,
                "ref": ref.model_dump(mode="json"),
                "columns": columns,
                "sampling": (sampling or SamplingPolicy()).model_dump(mode="json"),
                "config": cfg.model_dump(mode="json"),
                "force": force,
            }
            return self._job_runner.submit(
                "profile_dataset",
                payload,
                source_id=ref.source_id,
                idempotency_key=None if force else f"profile:{workspace_id}:{c_key}",
            )

        rec = self.run_profile(
            principal,
            ref,
            columns=columns,
            sampling=sampling,
            config=cfg,
            force=force,
        )
        return rec.run_id

    def run_profile(
        self,
        principal: Principal,
        ref: DatasetRef,
        *,
        columns: list[str] | None = None,
        sampling: SamplingPolicy | None = None,
        config: ProfilingConfig | None = None,
        progress: ProgressReporter | None = None,
        force: bool = False,
    ) -> ProfileRunRecord:
        """Execute a profiling run synchronously with caching and cooperative cancellation."""
        self._authorizer.require(principal, Permission.PROFILE_RUN, environment=ref.environment)
        workspace_id = self._require_workspace(principal)
        cfg = config or ProfilingConfig()
        cfg_hash = cfg.config_hash()
        c_key = f"{ref.version_id}:{cfg_hash}"

        if not force and columns is None:
            cached = self._repo.get_by_cache_key(workspace_id, c_key)
            if cached is not None:
                return cached

        engine = self._engines.get(ref.kind)
        if engine is None:
            raise validation_error(
                f"No profiling engine configured for source kind {ref.kind.value}"
            )

        reporter = progress or _NoOpProgressReporter()
        if reporter.cancelled():
            raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled before start")

        previous = self._repo.get_latest_run(workspace_id, ref.dataset_id)
        table_profile = engine.profile(
            ref,
            columns=columns,
            sampling=sampling or SamplingPolicy(),
            progress=reporter,
        )

        # Cancellation mid-run commits nothing
        if reporter.cancelled():
            raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled")

        delta: ProfileDelta | None = None
        is_stale = False
        if previous is not None:
            delta = compute_profile_deltas(
                previous.profile,
                table_profile,
                stale_drift_pct=cfg.stale_row_drift_pct,
            )
            is_stale = delta.is_stale_source

        has_partial_errors = any(c.error is not None for c in table_profile.columns)
        record = ProfileRunRecord(
            run_id=new_id(),
            workspace_id=workspace_id,
            dataset_id=ref.dataset_id,
            version_id=ref.version_id,
            config_hash=cfg_hash,
            cache_key=c_key,
            profile=table_profile,
            delta=delta,
            is_stale_source=is_stale,
            has_partial_errors=has_partial_errors,
        )
        return self._repo.save_run(record)

    def get_run(self, principal: Principal, run_id: Id) -> ProfileRunRecord:
        """Fetch a profiling run by id, enforcing workspace isolation."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        workspace_id = self._require_workspace(principal)
        rec = self._repo.get_run(workspace_id, run_id)
        if rec is None:
            raise not_found("profile_run", run_id)
        return rec

    def get_latest_run(
        self,
        principal: Principal,
        dataset_id: Id,
        *,
        version_id: Id | None = None,
    ) -> ProfileRunRecord:
        """Fetch the latest profiling run for a dataset (or version)."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        workspace_id = self._require_workspace(principal)
        rec = self._repo.get_latest_run(workspace_id, dataset_id, version_id=version_id)
        if rec is None:
            raise not_found("profile_run", dataset_id)
        return rec

    def get_column_detail(
        self, principal: Principal, run_id: Id, column_name: str
    ) -> ColumnProfile:
        """Fetch a single column's profile from a stored run."""
        self._authorizer.require(principal, Permission.DATASET_READ)
        workspace_id = self._require_workspace(principal)
        col = self._repo.get_column(workspace_id, run_id, column_name)
        if col is None:
            raise not_found("column_profile", column_name)
        return col

    def _require_workspace(self, principal: Principal) -> Id:
        if not principal.workspace_id:
            raise validation_error("Workspace context is required")
        return principal.workspace_id


__all__ = ["ProfilingService", "make_cache_key"]
