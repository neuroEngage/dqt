"""Canonical JSON serialization and SHA-256 hashing."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def _normalize_float(val: float) -> int | float:
    if math.isnan(val) or math.isinf(val):
        raise ValueError("Cannot canonically serialize NaN or Infinity")
    if val == 0.0:
        return 0
    return int(val) if val.is_integer() else val


def _normalize(obj: Any) -> Any:
    """Recursively normalize values for canonical JSON.

    - Dict keys sorted.
    - Integer-valued floats (e.g. ``1.0``) normalized to ``int`` (``1``).
    - ``-0.0`` normalized to ``0``.
    - ``NaN`` and ``Inf`` rejected to prevent non-standard JSON.
    """
    result: Any = obj
    if isinstance(obj, float):
        result = _normalize_float(obj)
    elif isinstance(obj, dict):
        result = {str(k): _normalize(v) for k, v in sorted(obj.items(), key=lambda kv: str(kv[0]))}
    elif isinstance(obj, (list, tuple)):
        result = [_normalize(v) for v in obj]
    elif hasattr(obj, "model_dump"):
        result = _normalize(obj.model_dump(mode="json"))
    return result


def canonical_json(obj: Any) -> str:
    """Return deterministic, compact canonical JSON for any JSON-compatible object."""
    normalized = _normalize(obj)
    return json.dumps(normalized, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_canonical(obj: Any) -> str:
    """Return hex SHA-256 of the canonical JSON representation of ``obj``."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def sha256_text(text: str) -> str:
    """Return hex SHA-256 of a UTF-8 string."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
