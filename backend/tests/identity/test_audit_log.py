"""Tests for append-only hash-chained SqlAuditLog."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlalchemy import update
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.models import AuditEvent
from dq.contracts.ports import AuditLog
from dq.identity.adapters.repo import SqlAuditLog
from dq.identity.models import AuditEventORM
from dq.platform.db import session_scope
from dq.platform.logging import REDACTED


@pytest.mark.unit
def test_audit_log_conformance_and_no_update_delete_api(audit_log: SqlAuditLog) -> None:
    assert isinstance(audit_log, AuditLog)
    assert not hasattr(audit_log, "update")
    assert not hasattr(audit_log, "delete")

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
    s1 = audit_log.record(ev1)
    s2 = audit_log.record(ev2)

    assert s1.prev_hash is None
    assert s1.hash is not None
    assert s2.prev_hash == s1.hash
    assert audit_log.verify_chain() is True


@pytest.mark.unit
def test_concurrent_audit_writes_keep_one_linear_chain(audit_log: SqlAuditLog) -> None:
    def _write(idx: int) -> AuditEvent:
        return audit_log.record(
            AuditEvent(
                event_id=f"ev-{idx:03d}",
                at=datetime(2026, 1, 1, 0, 0, idx % 60, tzinfo=UTC),
                actor_id="u1",
                workspace_id="w1",
                action="concurrent.test",
                target_type="test",
                target_id=str(idx),
            )
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(_write, range(24)))

    assert len(results) == 24
    assert audit_log.verify_chain() is True
    page = audit_log.list_events(limit=50)
    assert page.total == 24


@pytest.mark.unit
def test_tampering_with_stored_event_makes_verify_chain_false(
    audit_log: SqlAuditLog,
    session_factory: sessionmaker[Session],
) -> None:
    for i in range(3):
        audit_log.record(
            AuditEvent(
                event_id=f"e-{i}",
                at=datetime(2026, 1, 1, 0, i, 0, tzinfo=UTC),
                actor_id="u1",
                workspace_id="w1",
                action="fix.approved",
                target_type="fix",
                target_id=f"f-{i}",
            )
        )
    assert audit_log.verify_chain() is True

    # Simulate direct DB tampering on the middle row
    with session_scope(session_factory) as db:
        db.execute(
            update(AuditEventORM)
            .where(AuditEventORM.event_id == "e-1")
            .values(action="fix.reverted")
        )

    assert audit_log.verify_chain() is False


@pytest.mark.unit
def test_audit_detail_never_contains_secrets(audit_log: SqlAuditLog) -> None:
    stored = audit_log.record(
        AuditEvent(
            event_id="e-sec",
            at=datetime(2026, 1, 1, tzinfo=UTC),
            actor_id="u1",
            workspace_id="w1",
            action="auth.login",
            target_type="user",
            target_id="u1",
            detail={
                "password": "my-secret-password",
                "api_key": SecretStr("sk-123456"),
                "nested": {"token": "tok-xyz", "safe": "ok"},
            },
        )
    )
    assert stored.detail["password"] == REDACTED
    assert stored.detail["api_key"] == REDACTED
    assert stored.detail["nested"] == {"token": REDACTED, "safe": "ok"}
    assert audit_log.verify_chain() is True
