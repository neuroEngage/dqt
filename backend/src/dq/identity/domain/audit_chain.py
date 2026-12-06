"""Pure audit hash-chain calculation."""

from __future__ import annotations

from datetime import UTC, datetime

from dq.contracts.models import AuditEvent
from dq.platform.hashing import sha256_canonical


def normalize_utc(dt: datetime) -> datetime:
    """Normalize a datetime to UTC (attaching UTC if naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def compute_audit_hash(event: AuditEvent, prev_hash: str | None) -> str:
    """Compute the canonical SHA-256 hash for an audit event chained to ``prev_hash``."""
    payload = {
        "event_id": event.event_id,
        "at": normalize_utc(event.at).isoformat(),
        "actor_id": event.actor_id,
        "workspace_id": event.workspace_id,
        "action": event.action,
        "target_type": event.target_type,
        "target_id": event.target_id,
        "detail": event.detail,
        "prev_hash": prev_hash,
    }
    return sha256_canonical(payload)
