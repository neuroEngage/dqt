"""Pure catalog classification helpers for PostgreSQL types and table estimates."""

from __future__ import annotations

# PostgreSQL data types kept in the catalog but flagged as non-profilable.
_NON_PROFILABLE_EXACT = frozenset(
    {
        "json",
        "jsonb",
        "bytea",
        "xml",
        "tsvector",
        "tsquery",
        "geometry",
        "geography",
        "point",
        "line",
        "lseg",
        "box",
        "path",
        "polygon",
        "circle",
        "cidr",
        "inet",
        "macaddr",
        "macaddr8",
        "bit",
        "varbit",
        "bit varying",
        "pg_lsn",
        "txid_snapshot",
        "pg_snapshot",
    }
)

_NON_PROFILABLE_KINDS = frozenset({"e", "d"})  # enum ('e'), domain ('d')


def is_profilable_type(data_type: str, *, typtype: str | None = None) -> bool:
    """Return False for complex/opaque PostgreSQL types (enum, array, jsonb, geometry, domain).

    Edge cases:
    - Arrays (``ARRAY``, ``integer[]``, ``_int4``) are kept in catalog but non-profilable.
    - User-defined enums (``typtype='e'``) and domains (``typtype='d'``) are non-profilable.
    - PostGIS/geometric/JSON/binary types are non-profilable.
    """
    if typtype is not None and typtype.lower() in _NON_PROFILABLE_KINDS:
        return False

    norm = data_type.strip().lower()
    if not norm:
        return False
    if norm.endswith("[]") or norm == "array" or "[]" in norm:
        return False
    if norm == "user-defined":
        return False

    base = norm.split("(", 1)[0].strip()
    return base not in _NON_PROFILABLE_EXACT


def normalize_row_estimate(reltuples: float | int | None) -> int | None:
    """Convert ``pg_class.reltuples`` to an integer estimate or ``None`` when unknown.

    PostgreSQL uses ``reltuples = -1`` for tables that have never been analyzed.
    """
    if reltuples is None or reltuples < 0:
        return None
    return int(reltuples)
