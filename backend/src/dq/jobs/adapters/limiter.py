"""ConcurrencyLimiter port with in-memory and PostgreSQL advisory-lock implementations."""

from __future__ import annotations

import threading
import zlib
from typing import Protocol, runtime_checkable

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from dq.contracts.models import Id

DEFAULT_MAX_PARALLEL_PER_SOURCE = 3


@runtime_checkable
class ConcurrencyLimiter(Protocol):
    """Limits parallel jobs per data source (default 3)."""

    def acquire(
        self,
        source_id: Id,
        job_id: Id,
        *,
        limit: int = DEFAULT_MAX_PARALLEL_PER_SOURCE,
    ) -> bool:
        """Try to acquire a slot for *job_id* under *source_id*. Returns False if full."""

    def release(self, source_id: Id, job_id: Id) -> None:
        """Release the slot held by *job_id* under *source_id* (no-op if not held)."""

    def active_count(self, source_id: Id) -> int:
        """Return the number of currently active slots for *source_id*."""


class InMemoryConcurrencyLimiter:
    """Thread-safe in-memory ConcurrencyLimiter for dev and unit tests."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: dict[Id, set[Id]] = {}

    def acquire(
        self,
        source_id: Id,
        job_id: Id,
        *,
        limit: int = DEFAULT_MAX_PARALLEL_PER_SOURCE,
    ) -> bool:
        if limit < 1:
            return False
        with self._lock:
            holders = self._active.setdefault(source_id, set())
            if job_id in holders:
                return True
            if len(holders) >= limit:
                return False
            holders.add(job_id)
            return True

    def release(self, source_id: Id, job_id: Id) -> None:
        with self._lock:
            holders = self._active.get(source_id)
            if not holders:
                return
            holders.discard(job_id)
            if not holders:
                self._active.pop(source_id, None)

    def active_count(self, source_id: Id) -> int:
        with self._lock:
            return len(self._active.get(source_id, ()))


def _advisory_key(source_id: Id) -> int:
    """Deterministic signed 32-bit integer key for PostgreSQL two-arg advisory locks."""
    unsigned = zlib.crc32(source_id.encode("utf-8")) & 0x7FFFFFFF
    return int(unsigned)


class PostgresAdvisoryLimiter:
    """PostgreSQL session-level advisory-lock ConcurrencyLimiter.

    Uses ``pg_try_advisory_lock(source_key, slot_index)`` across slots ``0..limit-1``.
    Each held slot keeps its dedicated connection open until ``release()`` unlocks it.
    """

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._held: dict[tuple[Id, Id], tuple[Connection, int, int]] = {}

    def acquire(
        self,
        source_id: Id,
        job_id: Id,
        *,
        limit: int = DEFAULT_MAX_PARALLEL_PER_SOURCE,
    ) -> bool:
        if limit < 1:
            return False
        key1 = _advisory_key(source_id)
        with self._lock:
            if (source_id, job_id) in self._held:
                return True
            conn = self._engine.connect()
            try:
                for slot in range(limit):
                    acquired = conn.execute(
                        text("SELECT pg_try_advisory_lock(:k1, :k2)"),
                        {"k1": key1, "k2": slot},
                    ).scalar()
                    if bool(acquired):
                        self._held[(source_id, job_id)] = (conn, key1, slot)
                        return True
            except Exception:
                conn.close()
                raise
            conn.close()
            return False

    def release(self, source_id: Id, job_id: Id) -> None:
        with self._lock:
            entry = self._held.pop((source_id, job_id), None)
        if entry is None:
            return
        conn, key1, slot = entry
        try:
            conn.execute(
                text("SELECT pg_advisory_unlock(:k1, :k2)"),
                {"k1": key1, "k2": slot},
            )
        finally:
            conn.close()

    def active_count(self, source_id: Id) -> int:
        with self._lock:
            return sum(1 for (sid, _) in self._held if sid == source_id)
