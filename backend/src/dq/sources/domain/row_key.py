"""Pure row-key resolution and sample uniqueness validation."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import polars as pl

from dq.contracts.enums import ErrorCode
from dq.contracts.models import ColumnInfo
from dq.platform.errors import AppError

RowKeySource = Literal["primary_key", "unique_index", "user", "none"]


@dataclass(frozen=True, slots=True)
class RowKeyResolution:
    """Resolved row key columns, provenance, and any uniqueness warnings."""

    columns: list[str]
    source: RowKeySource
    warnings: list[str]


def resolve_row_key(
    columns: list[ColumnInfo],
    *,
    user_keys: list[str] | None = None,
) -> RowKeyResolution:
    """Resolve row key in priority order: user choice -> PK -> unique non-null index -> none.

    Edge cases:
    - Raises ``VALIDATION_ERROR`` if ``user_keys`` is empty or references unknown columns.
    - Tables with no PK and no unique non-null column return ``columns=[]``, ``source="none"``,
      and a warning prompting the user to select a row key.
    """
    col_names = {c.name for c in columns}
    if user_keys is not None:
        if not user_keys:
            raise AppError(ErrorCode.VALIDATION_ERROR, "Row key must contain at least one column")
        missing = [k for k in user_keys if k not in col_names]
        if missing:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Row key column(s) not found: {', '.join(missing)}",
                {"missing_columns": missing},
            )
        return RowKeyResolution(columns=list(user_keys), source="user", warnings=[])

    pk_cols = [c.name for c in columns if c.is_pk]
    if pk_cols:
        return RowKeyResolution(columns=pk_cols, source="primary_key", warnings=[])

    unique_non_null = [c.name for c in columns if c.is_unique and not c.nullable]
    if unique_non_null:
        return RowKeyResolution(columns=[unique_non_null[0]], source="unique_index", warnings=[])

    return RowKeyResolution(
        columns=[],
        source="none",
        warnings=["No primary key or unique non-null index found; please choose a row key."],
    )


def validate_row_key_uniqueness(df: pl.DataFrame, row_key: list[str]) -> list[str]:
    """Validate row-key uniqueness and non-nullness on a sample DataFrame.

    Returns a list of human-readable warnings (empty when valid).
    """
    if not row_key:
        return ["No row key configured."]

    missing = [k for k in row_key if k not in df.columns]
    if missing:
        return [f"Row key column(s) missing from sample: {', '.join(missing)}."]

    if df.height == 0:
        return []

    warnings: list[str] = []
    null_cols = [k for k in row_key if df[k].null_count() > 0]
    if null_cols:
        warnings.append(f"Row key column(s) contain NULL values in sample: {', '.join(null_cols)}.")

    unique_count = df.select(row_key).unique().height
    if unique_count < df.height:
        dup_count = df.height - unique_count
        warnings.append(
            f"Row key ({', '.join(row_key)}) is not unique in sample: "
            f"{dup_count} duplicate row(s) detected."
        )
    return warnings
