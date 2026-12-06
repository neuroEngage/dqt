"""Time-ordered, URL-safe unique identifier generation."""

from __future__ import annotations

import os
import threading
import time

_LOCK = threading.Lock()
_LAST_MS = 0
_SEQ = 0


def new_id() -> str:
    """Generate a lexicographically sortable 26-char time-ordered ID.

    Layout: 12 hex chars of millisecond timestamp + 4 hex chars sequence + 10 hex chars random.
    Monotonic within the same process even under tight loops.
    """
    global _LAST_MS, _SEQ  # noqa: PLW0603
    with _LOCK:
        now_ms = time.time_ns() // 1_000_000
        if now_ms <= _LAST_MS:
            _SEQ = (_SEQ + 1) & 0xFFFF
            if _SEQ == 0:
                _LAST_MS += 1
            ts = _LAST_MS
        else:
            _LAST_MS = now_ms
            _SEQ = 0
            ts = now_ms
        seq = _SEQ
    rand_hex = os.urandom(5).hex()
    return f"{ts:012x}{seq:04x}{rand_hex}"
