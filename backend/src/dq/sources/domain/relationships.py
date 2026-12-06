"""Pure relationship graph helpers: declared FKs plus optional inferred links."""

from __future__ import annotations

from dq.contracts.models import ColumnInfo, Relationship

_TYPE_FAMILIES: dict[str, str] = {
    "smallint": "int",
    "int2": "int",
    "integer": "int",
    "int": "int",
    "int4": "int",
    "bigint": "int",
    "int8": "int",
    "serial": "int",
    "bigserial": "int",
    "uuid": "uuid",
    "text": "str",
    "varchar": "str",
    "character varying": "str",
    "char": "str",
    "character": "str",
}


def _type_family(data_type: str) -> str:
    base = data_type.strip().lower().split("(", 1)[0].strip()
    return _TYPE_FAMILIES.get(base, base)


_MIN_PLURAL_LEN = 3


def _singular_candidates(table_name: str) -> set[str]:
    lower = table_name.lower()
    candidates = {lower}
    if lower.endswith("ies") and len(lower) > _MIN_PLURAL_LEN:
        candidates.add(lower[:-3] + "y")
    elif lower.endswith("ses") and len(lower) > _MIN_PLURAL_LEN:
        candidates.add(lower[:-2])
    elif lower.endswith("s") and len(lower) > 1:
        candidates.add(lower[:-1])
    return candidates


def infer_relationships(
    tables_columns: dict[str, list[ColumnInfo]],
    declared: list[Relationship],
    *,
    include_inferred: bool = True,
) -> list[Relationship]:
    """Return declared relationships and optionally inferred FK links.

    Edge cases:
    - Never duplicates a relationship already declared as a foreign key.
    - Matches ``<table>_id`` or identical single-column PK names with compatible types.
    - Skips self-references during inference (declared self-FKs are preserved).
    """
    result = list(declared)
    if not include_inferred:
        return result

    declared_keys = {
        (r.from_table, tuple(r.from_columns), r.to_table, tuple(r.to_columns)) for r in declared
    }

    # Build lookup of single-column PKs per table
    single_pks: dict[str, ColumnInfo] = {}
    for full_table, cols in tables_columns.items():
        pks = [c for c in cols if c.is_pk]
        if len(pks) == 1:
            single_pks[full_table] = pks[0]

    for from_table, cols in sorted(tables_columns.items()):
        for col in cols:
            if col.is_fk:
                continue
            col_lower = col.name.lower()
            col_family = _type_family(col.data_type)
            for to_table, pk_col in sorted(single_pks.items()):
                if to_table == from_table:
                    continue
                if _type_family(pk_col.data_type) != col_family:
                    continue
                _, short_to = to_table.split(".", 1) if "." in to_table else ("", to_table)
                expected_names = {f"{s}_id" for s in _singular_candidates(short_to)}
                if pk_col.name.lower() != "id":
                    expected_names.add(pk_col.name.lower())
                if col_lower in expected_names:
                    key = (from_table, (col.name,), to_table, (pk_col.name,))
                    if key not in declared_keys:
                        declared_keys.add(key)
                        result.append(
                            Relationship(
                                from_table=from_table,
                                from_columns=[col.name],
                                to_table=to_table,
                                to_columns=[pk_col.name],
                                inferred=True,
                            )
                        )
    return result
