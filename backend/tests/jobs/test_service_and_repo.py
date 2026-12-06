"""Tests for repo, monotonic progress, timeouts, limiter, and retries (T7.2, T7.5, T7.7)."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from dq.contracts.enums import ErrorCode, JobStatus
from dq.contracts.ports import ProgressReporter
from dq.jobs import (
    ConcurrencyLimiter,
    InMemoryConcurrencyLimiter,
    InMemoryJobRepository,
    JobEntry,
    JobService,
    PostgresAdvisoryLimiter,
    RetryPolicy,
    SqlJobRepository,
    is_transient_error,
)
from dq.platform.clock import FixedClock
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError, forbidden, validation_error


@pytest.mark.unit
def test_monotonic_progress_in_memory_and_sql() -> None:
    mem_repo = InMemoryJobRepository()
    entry = JobEntry(job_id="j1", kind="profile_dataset")
    mem_repo.create(entry)
    mem_repo.update_progress("j1", 60.0, "step 1")
    mem_repo.update_progress("j1", 25.0, "backwards")
    assert mem_repo.get("j1").progress_pct == 60.0
    mem_repo.update_progress("j1", 150.0, "clamped")
    assert mem_repo.get("j1").progress_pct == 100.0

    engine = create_metadata_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sql_repo = SqlJobRepository(create_session_factory(engine))
    _, created = sql_repo.create(JobEntry(job_id="j2", kind="assess_dataset", idempotency_key="k2"))
    assert created is True
    _, created_dup = sql_repo.create(
        JobEntry(job_id="j3", kind="assess_dataset", idempotency_key="k2")
    )
    assert created_dup is False
    sql_repo.update_progress("j2", 40.0, "forty")
    sql_repo.update_progress("j2", 10.0, "ignored backwards")
    assert sql_repo.get("j2").progress_pct == 40.0


@pytest.mark.unit
def test_soft_and_hard_time_limits_and_stale_reaper() -> None:
    clock = FixedClock(datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC))
    service = JobService(clock=clock)

    def _soft_timeout_handler(_payload: dict[str, Any], progress: ProgressReporter) -> str | None:
        progress.report(20.0, "started")
        clock.advance(seconds=15)
        if progress.cancelled():
            return None
        return "should-not-reach"

    service.register_handler("profile_dataset", _soft_timeout_handler)
    j_soft, _ = service.submit("profile_dataset", {"dataset_id": "d1"}, soft_timeout_s=10.0)
    info_soft = service.execute(j_soft)
    assert info_soft.status == JobStatus.FAILED
    assert info_soft.error_code == ErrorCode.QUERY_TIMEOUT.value

    def _hard_timeout_handler(_payload: dict[str, Any], _progress: ProgressReporter) -> str:
        time.sleep(0.25)
        return "too-late"

    service.register_handler("assess_dataset", _hard_timeout_handler)
    j_hard, _ = service.submit("assess_dataset", {"dataset_id": "d1"}, hard_timeout_s=0.05)
    info_hard = service.execute(j_hard)
    assert info_hard.status == JobStatus.FAILED
    assert info_hard.error_code == ErrorCode.QUERY_TIMEOUT.value

    # Worker killed mid-run -> stale RUNNING job reaped to FAILED and limiter released
    j_stale, _ = service.submit("profile_dataset", {"dataset_id": "d2"}, source_id="src-1")
    service.limiter.acquire("src-1", j_stale)
    service.repo.update(
        j_stale,
        status=JobStatus.RUNNING,
        started_at=clock.now(),
        heartbeat_at=clock.now(),
    )
    clock.advance(seconds=600)
    reaped = service.reap_stale_jobs(stale_after_s=300.0)
    assert reaped == [j_stale]
    assert service.get(j_stale).status == JobStatus.FAILED
    assert service.limiter.active_count("src-1") == 0


@pytest.mark.unit
def test_in_memory_concurrency_limiter_and_queue_dispatch() -> None:
    limiter = InMemoryConcurrencyLimiter()
    assert isinstance(limiter, ConcurrencyLimiter)

    assert limiter.acquire("s1", "j1") is True
    assert limiter.acquire("s1", "j2") is True
    assert limiter.acquire("s1", "j3") is True
    assert limiter.acquire("s1", "j4") is False
    assert limiter.active_count("s1") == 3

    # Different source is independent
    assert limiter.acquire("s2", "j5") is True
    limiter.release("s1", "j2")
    assert limiter.acquire("s1", "j4") is True
    assert limiter.active_count("s1") == 3

    # Service queues 4th job when 3 slots are active, then dispatches when slot frees
    service = JobService(limiter=limiter)
    ran: list[str] = []
    service.register_handler("assess_dataset", lambda p, _pr: ran.append(p["id"]) or "ok")
    j_queued, _ = service.submit("assess_dataset", {"id": "queued-4"}, source_id="s1")
    info = service.execute(j_queued)
    assert info.status == JobStatus.QUEUED
    assert ran == []

    # Release all 3 slots and execute a new job -> queued job gets dispatched too
    for jid in ("j1", "j3", "j4"):
        limiter.release("s1", jid)
    j_next, _ = service.submit("assess_dataset", {"id": "fifth"}, source_id="s1")
    service.execute(j_next)
    assert "queued-4" in ran
    assert "fifth" in ran


@pytest.mark.unit
def test_postgres_advisory_limiter_with_mock_engine() -> None:
    conn = MagicMock()
    # First 3 acquires succeed on slot 0, 1, 2; 4th returns False for all 3 slots
    conn.execute.return_value.scalar.side_effect = [
        True,
        True,
        True,
        False,
        False,
        False,
        True,  # unlock
    ]
    engine = MagicMock()
    engine.connect.return_value = conn

    limiter = PostgresAdvisoryLimiter(engine)
    assert isinstance(limiter, ConcurrencyLimiter)
    assert limiter.acquire("src-pg", "j1", limit=3) is True
    assert limiter.acquire("src-pg", "j2", limit=3) is True
    assert limiter.acquire("src-pg", "j3", limit=3) is True
    assert limiter.acquire("src-pg", "j4", limit=3) is False
    assert limiter.active_count("src-pg") == 3

    limiter.release("src-pg", "j1")
    assert limiter.active_count("src-pg") == 2


@pytest.mark.pg
def test_postgres_advisory_limiter_live_pg() -> None:
    pg_url = os.environ.get("DQ_TEST_PG_URL")
    if not pg_url:
        pytest.skip("DQ_TEST_PG_URL not set")
    engine = create_metadata_engine(pg_url)
    limiter = PostgresAdvisoryLimiter(engine)
    try:
        assert limiter.acquire("pg-src-test", "j1", limit=2) is True
        assert limiter.acquire("pg-src-test", "j2", limit=2) is True
        assert limiter.acquire("pg-src-test", "j3", limit=2) is False
    finally:
        limiter.release("pg-src-test", "j1")
        limiter.release("pg-src-test", "j2")


@pytest.mark.unit
def test_retry_policy_transient_vs_permanent() -> None:
    policy = RetryPolicy(max_attempts=4, base_delay_s=1.0, max_delay_s=5.0, backoff_factor=2.0)
    assert policy.delay_for_attempt(1) == 1.0
    assert policy.delay_for_attempt(2) == 2.0
    assert policy.delay_for_attempt(3) == 4.0
    assert policy.delay_for_attempt(4) == 5.0  # capped

    assert is_transient_error(ConnectionResetError("reset")) is True
    assert is_transient_error(TimeoutError("timed out")) is True
    assert is_transient_error(RuntimeError("deadlock detected")) is True
    assert is_transient_error(AppError(ErrorCode.CONNECTION_TIMEOUT, "timeout")) is True

    assert is_transient_error(validation_error("bad input")) is False
    assert is_transient_error(forbidden("no access")) is False
    assert is_transient_error(ValueError("bad")) is False
    assert is_transient_error(PermissionError("denied")) is False

    # Service retries transient errors with exponential backoff and succeeds on attempt 3
    delays: list[float] = []
    service = JobService(retry_policy=policy, sleep_fn=delays.append)
    attempts = 0

    def _flaky(_payload: dict[str, Any], _progress: ProgressReporter) -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise ConnectionResetError("connection reset by peer")
        return "recovered"

    service.register_handler("profile_dataset", _flaky)
    j_ok, _ = service.submit("profile_dataset", {"dataset_id": "d1"})
    info = service.execute(j_ok)
    assert info.status == JobStatus.SUCCEEDED
    assert info.result_ref == "recovered"
    assert delays == [1.0, 2.0]

    # Validation and permission errors NEVER retry
    perm_attempts = 0

    def _perm_fail(_payload: dict[str, Any], _progress: ProgressReporter) -> str:
        nonlocal perm_attempts
        perm_attempts += 1
        raise forbidden("nope")

    service.register_handler("assess_dataset", _perm_fail)
    j_perm, _ = service.submit("assess_dataset", {"dataset_id": "d1"})
    info_perm = service.execute(j_perm)
    assert info_perm.status == JobStatus.FAILED
    assert info_perm.error_code == ErrorCode.FORBIDDEN.value
    assert perm_attempts == 1
