"""Tests for ProfilingService, repositories, and FastAPI router (T3.6, T3.7)."""

from __future__ import annotations

import polars as pl
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from dq.contracts.enums import ErrorCode, Role, SourceKind
from dq.contracts.models import DatasetRef, Principal, SamplingPolicy
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError
from dq.profiling.adapters.polars_profiler import PolarsProfiler
from dq.profiling.adapters.repo import (
    InMemoryProfileRepository,
    SqlAlchemyProfileRepository,
)
from dq.profiling.api import create_profiling_router
from dq.profiling.domain.stats import ProfilingConfig
from dq.profiling.service import ProfilingService
from dq.testing.fakes import (
    FakeAuthorizer,
    FakeClock,
    FakeDatasetReader,
    FakeJobRunner,
    FakeProgressReporter,
)

pytestmark = pytest.mark.unit


def _principal(workspace_id: str = "ws1", roles: list[Role] | None = None) -> Principal:
    return Principal(
        user_id="u1",
        email="analyst@example.com",
        workspace_id=workspace_id,
        roles=roles or [Role.ANALYST],
    )


def _ref(dataset_id: str = "ds1", version_id: str = "v1") -> DatasetRef:
    return DatasetRef(
        dataset_id=dataset_id,
        version_id=version_id,
        source_id="src1",
        kind=SourceKind.FILE,
        relation="memory",
    )


def test_service_caching_deltas_stale_and_cancellation(clock: FakeClock) -> None:
    df1 = pl.DataFrame({"a": [1, 2, 3], "b": ["x", "y", "z"]})
    reader = FakeDatasetReader({"ds1": df1})
    repo = InMemoryProfileRepository()
    svc = ProfilingService(
        repo=repo,
        engines={SourceKind.FILE: PolarsProfiler(reader, clock=clock)},
        authorizer=FakeAuthorizer(),
        clock=clock,
    )
    p = _principal()

    # First run
    r1 = svc.run_profile(p, _ref("ds1", "v1"))
    assert r1.delta is None
    assert r1.is_stale_source is False

    # Cache hit on same version_id + config_hash
    r1_cached = svc.run_profile(p, _ref("ds1", "v1"))
    assert r1_cached.run_id == r1.run_id

    # Cancellation mid-run commits nothing
    cancel_rep = FakeProgressReporter(cancel_after=1)
    with pytest.raises(AppError) as exc_info:
        svc.run_profile(p, _ref("ds1", "v2"), progress=cancel_rep)
    assert exc_info.value.code == ErrorCode.JOB_CANCELLED
    assert svc.get_latest_run(p, "ds1").run_id == r1.run_id

    # Second run with > 10% row drift -> stale source + delta
    df2 = pl.DataFrame({"a": [1, 2, 3, 4, 5], "b": ["x", "y", "z", "w", "q"]})
    reader.register("ds1", df2)
    r2 = svc.run_profile(p, _ref("ds1", "v2"))
    assert r2.is_stale_source is True
    assert r2.delta is not None
    assert r2.delta.row_count_delta == 2

    # Workspace isolation
    other = _principal(workspace_id="ws2")
    with pytest.raises(AppError) as nf:
        svc.get_run(other, r1.run_id)
    assert nf.value.code == ErrorCode.NOT_FOUND

    # Viewer cannot profile
    viewer = _principal(roles=[Role.VIEWER])
    with pytest.raises(AppError) as forb:
        svc.run_profile(viewer, _ref("ds1", "v3"))
    assert forb.value.code == ErrorCode.FORBIDDEN


def test_sqlalchemy_repo_roundtrip(clock: FakeClock) -> None:
    engine = create_metadata_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    repo = SqlAlchemyProfileRepository(factory)

    df = pl.DataFrame({"a": [10, 20, 30]})
    reader = FakeDatasetReader({"ds1": df})
    svc = ProfilingService(
        repo=repo,
        engines={SourceKind.FILE: PolarsProfiler(reader, clock=clock)},
        authorizer=FakeAuthorizer(),
        clock=clock,
    )
    p = _principal()
    rec = svc.run_profile(p, _ref("ds1", "v1"), config=ProfilingConfig())
    fetched = svc.get_run(p, rec.run_id)
    assert fetched.run_id == rec.run_id
    assert fetched.profile.row_count == 3
    col = svc.get_column_detail(p, rec.run_id, "a")
    assert col.mean == 20.0


def test_api_routes(clock: FakeClock) -> None:
    df = pl.DataFrame({"a": [1, 2, 3]})
    reader = FakeDatasetReader({"ds1": df})
    repo = InMemoryProfileRepository()
    job_runner = FakeJobRunner()
    svc = ProfilingService(
        repo=repo,
        engines={SourceKind.FILE: PolarsProfiler(reader, clock=clock)},
        authorizer=FakeAuthorizer(),
        clock=clock,
        job_runner=job_runner,
    )
    p = _principal()

    def _run_job(payload: dict, progress: FakeProgressReporter) -> str:
        rec = svc.run_profile(
            p,
            DatasetRef.model_validate(payload["ref"]),
            columns=payload["columns"],
            sampling=SamplingPolicy.model_validate(payload["sampling"]),
            config=ProfilingConfig.model_validate(payload["config"]),
            progress=progress,
            force=payload["force"],
        )
        return rec.run_id

    job_runner.register_handler("profile_dataset", _run_job)

    app = FastAPI()
    app.include_router(create_profiling_router(lambda: svc, lambda: p))
    client = TestClient(app)

    resp = client.post("/profiling/runs", json={"ref": _ref().model_dump(mode="json")})
    assert resp.status_code == 202
    job_id = resp.json()["job_id"]
    run_id = job_runner.get(job_id).result_ref
    assert run_id is not None

    r_get = client.get(f"/profiling/runs/{run_id}")
    assert r_get.status_code == 200
    assert r_get.json()["run_id"] == run_id

    r_latest = client.get("/profiling/datasets/ds1/latest")
    assert r_latest.status_code == 200
    assert r_latest.json()["run_id"] == run_id

    r_col = client.get(f"/profiling/runs/{run_id}/columns/a")
    assert r_col.status_code == 200
    assert r_col.json()["mean"] == 2.0
