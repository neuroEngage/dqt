"""Port conformance test suites (T10.3)."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from dq.contracts.enums import Environment, JobStatus, Permission, Role, SourceKind
from dq.contracts.models import AuditEvent, DatasetRef, Principal
from dq.contracts.ports import (
    AuditLog,
    Authorizer,
    Clock,
    DatasetReader,
    JobRunner,
    SecretVault,
    SourceConnector,
)
from dq.platform.errors import AppError
from dq.testing.fakes import (
    FakeAuditLog,
    FakeAuthorizer,
    FakeClock,
    FakeDatasetReader,
    FakeJobRunner,
    FakeProgressReporter,
    FakeSecretVault,
    FakeSourceConnector,
)


@pytest.mark.unit
def test_clock_conformance() -> None:
    clk: Clock = FakeClock()
    assert isinstance(clk, Clock)
    assert clk.now().tzinfo is not None


@pytest.mark.unit
def test_secret_vault_conformance() -> None:
    vault: SecretVault = FakeSecretVault()
    assert isinstance(vault, SecretVault)
    secret = "p@ss:w/rd#123"
    token = vault.encrypt(secret)
    assert secret not in token
    assert vault.decrypt(token) == secret


@pytest.mark.unit
def test_authorizer_conformance() -> None:
    auth: Authorizer = FakeAuthorizer()
    assert isinstance(auth, Authorizer)

    steward = Principal(
        user_id="u1", email="s@example.com", workspace_id="w1", roles=[Role.DATA_STEWARD]
    )
    analyst = Principal(
        user_id="u2", email="a@example.com", workspace_id="w1", roles=[Role.ANALYST]
    )
    admin = Principal(user_id="u0", email="adm@example.com", workspace_id="w1", is_admin=True)

    auth.require(steward, Permission.FIX_APPROVE, environment=Environment.PRODUCTION)
    with pytest.raises(AppError):
        auth.require(analyst, Permission.FIX_APPROVE)
    with pytest.raises(AppError):
        auth.require(admin, Permission.FIX_APPROVE, environment=Environment.PRODUCTION)

    auth.require_distinct_actor("u1", "u2")
    with pytest.raises(AppError):
        auth.require_distinct_actor("u1", "u1")


@pytest.mark.unit
def test_audit_log_conformance() -> None:
    log: AuditLog = FakeAuditLog()
    assert isinstance(log, AuditLog)
    ev1 = AuditEvent(
        event_id="e1",
        at=datetime(2026, 1, 1, tzinfo=UTC),
        actor_id="u1",
        workspace_id="w1",
        action="dataset.registered",
        target_type="dataset",
        target_id="d1",
    )
    ev2 = ev1.model_copy(update={"event_id": "e2", "action": "profile.started"})
    s1 = log.record(ev1)
    s2 = log.record(ev2)
    assert s1.hash is not None
    assert s2.prev_hash == s1.hash
    assert log.verify_chain() is True


@pytest.mark.unit
def test_source_connector_and_dataset_reader_conformance() -> None:
    df = pl.DataFrame({"id": [1, 2, 3], "name": ["a", "b", "c"]})
    conn: SourceConnector = FakeSourceConnector({"public.items": df})
    assert isinstance(conn, SourceConnector)
    assert conn.test().ok is True
    assert "public" in conn.list_schemas()
    page = conn.list_tables(schema="public", search=None, sort="name", offset=0, limit=10)
    assert page.total == 1
    assert len(conn.columns("public", "items")) == 2
    res = conn.run_readonly('SELECT count(*) AS n FROM "public"."items"', limit=10, timeout_s=5)
    assert res["n"][0] == 3
    conn.close()

    reader: DatasetReader = FakeDatasetReader({"d1": df})
    assert isinstance(reader, DatasetReader)
    ref = DatasetRef(
        dataset_id="d1",
        version_id="v1",
        source_id="s1",
        kind=SourceKind.FILE,
        relation="memory",
        row_key=["id"],
    )
    assert reader.scan(ref).collect().height == 3
    assert reader.sample(ref, ["id"], limit=2, seed=42).height == 2


@pytest.mark.unit
def test_job_runner_conformance() -> None:
    runner = FakeJobRunner()
    assert isinstance(runner, JobRunner)

    def _handler(payload: dict[str, object], prog: FakeProgressReporter) -> str:
        prog.report(50.0, "halfway")
        return f"done:{payload['id']}"

    runner.register_handler("demo", _handler)
    j1 = runner.submit("demo", {"id": "1"}, idempotency_key="k1")
    j2 = runner.submit("demo", {"id": "1"}, idempotency_key="k1")
    assert j1 == j2
    info = runner.get(j1)
    assert info.status == JobStatus.SUCCEEDED
    assert info.result_ref == "done:1"
