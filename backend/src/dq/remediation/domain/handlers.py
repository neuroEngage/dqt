"""FixHandler base class, registry, preview builder, and all 14 remediation handlers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, ClassVar

import polars as pl
from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlglot import exp

from dq.contracts.enums import SemanticType
from dq.contracts.models import (
    BeforeAfterRow,
    ColumnProfile,
    FixPreview,
    RecipeStep,
    TableProfile,
)
from dq.platform.errors import validation_error
from dq.remediation.domain.polars_ops import apply_polars_step, detect_date_ambiguity
from dq.remediation.domain.sql_handlers import step_to_select

_NUMERIC_DTYPES = frozenset(
    {
        "int8",
        "int16",
        "int32",
        "int64",
        "uint8",
        "uint16",
        "uint32",
        "uint64",
        "float32",
        "float64",
        "integer",
        "bigint",
        "smallint",
        "double",
        "double precision",
        "real",
        "numeric",
        "decimal",
        "number",
    }
)

_TEXT_DTYPES = frozenset({"utf8", "string", "str", "text", "varchar", "char", "character varying"})
_DATE_DTYPES = frozenset(
    {"date", "datetime", "timestamp", "timestamptz", "timestamp with time zone"}
)
_PII_SEMANTIC_TYPES = frozenset({SemanticType.EMAIL, SemanticType.PHONE, SemanticType.ID})
_MIN_MASK_LEN = 2
_MAX_DROP_PCT_NO_CONFIRM = 5.0
_MIN_CATEGORY_VARIANTS = 2
_FUZZY_CATEGORY_THRESHOLD = 85.0


def _norm_dtype(dtype: str) -> str:
    return dtype.strip().lower().split("(")[0]


def _is_numeric_dtype(dtype: str) -> bool:
    return _norm_dtype(dtype) in _NUMERIC_DTYPES


def _is_text_dtype(dtype: str) -> bool:
    return _norm_dtype(dtype) in _TEXT_DTYPES


def _is_date_dtype(dtype: str) -> bool:
    return _norm_dtype(dtype) in _DATE_DTYPES


def _find_col_profile(profile: TableProfile, column: str | None) -> ColumnProfile | None:
    if column is None:
        return None
    for cp in profile.columns:
        if cp.name == column:
            return cp
    return None


def mask_value(val: Any) -> Any:
    """Mask a sensitive/PII value so previews never leak raw values."""
    if val is None:
        return None
    s = str(val)
    if "@" in s:
        local, _, domain = s.partition("@")
        masked_local = f"{local[0]}***" if local else "***"
        dom_parts = domain.split(".")
        masked_dom = f"{dom_parts[0][0]}***" if dom_parts[0] else "***"
        tld = f".{'.'.join(dom_parts[1:])}" if len(dom_parts) > 1 else ""
        return f"{masked_local}@{masked_dom}{tld}"
    if len(s) <= _MIN_MASK_LEN:
        return "*" * len(s)
    return f"{s[0]}{'*' * min(len(s) - 2, 5)}{s[-1]}"


def build_preview(
    frame: pl.DataFrame,
    step: RecipeStep,
    *,
    key: list[str],
    limit: int,
    next_version_label: str = "",
    masked_columns: set[str] | None = None,
) -> FixPreview:
    """Compute a deterministic ``FixPreview`` for ``step`` on ``frame``.

    - Orders rows deterministically by ``key`` (or row index when ``key`` is empty).
    - Counts ``affected_rows`` and ``unresolved_nulls``.
    - Masks ``before``/``after`` values when the target column is in ``masked_columns``.
    """
    col = step.column
    masked = masked_columns or set()
    is_masked = col is not None and col in masked

    # Attach deterministic row index for fallback sorting and row tracking
    indexed = frame.with_row_index("__dq_row_idx")
    sort_cols = [c for c in key if c in frame.columns] or ["__dq_row_idx"]
    ordered_before = indexed.sort(sort_cols)

    after_df = apply_polars_step(ordered_before.lazy(), step).collect()

    if step.fix_type in ("drop_null_rows", "dedupe"):
        # Row-removing transforms: compare row indices kept vs dropped
        kept_indices = set(after_df["__dq_row_idx"].to_list())
        dropped_rows = ordered_before.filter(~pl.col("__dq_row_idx").is_in(list(kept_indices)))
        affected_count = dropped_rows.height
        sample_rows: list[BeforeAfterRow] = []
        for row in dropped_rows.head(limit).to_dicts():
            row_key = (
                {k: row[k] for k in key if k in row} if key else {"__row__": row["__dq_row_idx"]}
            )
            before_val = (
                row.get(col) if col else {k: v for k, v in row.items() if k != "__dq_row_idx"}
            )
            if is_masked:
                before_val = mask_value(before_val)
            sample_rows.append(BeforeAfterRow(key=row_key, before=before_val, after="<DROPPED>"))
        unresolved_nulls = int(after_df[col].null_count()) if col and col in after_df.columns else 0
        return FixPreview(
            affected_rows=affected_count,
            unresolved_nulls=unresolved_nulls,
            sample=sample_rows,
            next_version_label=next_version_label,
        )

    if col is None or col not in ordered_before.columns:
        return FixPreview(
            affected_rows=0,
            unresolved_nulls=0,
            sample=[],
            next_version_label=next_version_label,
        )

    before_series = ordered_before[col].to_list()
    after_series = after_df[col].to_list()
    before_dicts = ordered_before.to_dicts()

    changed_indices: list[int] = []
    for idx, (b_val, a_val) in enumerate(zip(before_series, after_series, strict=True)):
        if b_val != a_val and not (b_val is None and a_val is None):
            changed_indices.append(idx)

    sample_rows = []
    for idx in changed_indices[:limit]:
        row = before_dicts[idx]
        row_key = {k: row[k] for k in key if k in row} if key else {"__row__": row["__dq_row_idx"]}
        b_val = before_series[idx]
        a_val = after_series[idx]
        if is_masked:
            b_val = mask_value(b_val)
            a_val = mask_value(a_val)
        sample_rows.append(BeforeAfterRow(key=row_key, before=b_val, after=a_val))

    unresolved_nulls = int(after_df[col].null_count())
    return FixPreview(
        affected_rows=len(changed_indices),
        unresolved_nulls=unresolved_nulls,
        sample=sample_rows,
        next_version_label=next_version_label,
    )


class HandlerMetadata(BaseModel):
    """Describes a registered FixHandler for the API catalogue."""

    fix_type: str
    label: str
    description: str
    category: str
    requires_column: bool = True
    params_schema: dict[str, Any] = Field(default_factory=dict)


class BaseFixHandler:
    """Base class implementing the ``FixHandler`` protocol."""

    fix_type: str = ""
    label: str = ""
    description: str = ""
    category: str = "general"
    requires_column: bool = True
    params_schema: ClassVar[dict[str, Any]] = {}

    def metadata(self) -> HandlerMetadata:
        return HandlerMetadata(
            fix_type=self.fix_type,
            label=self.label,
            description=self.description,
            category=self.category,
            requires_column=self.requires_column,
            params_schema=dict(self.params_schema),
        )

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0

    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        return {"applicable": self.applicable(column), "params": {}, "reason": ""}

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        return step

    def apply(self, frame: pl.LazyFrame, step: RecipeStep) -> pl.LazyFrame:
        return apply_polars_step(frame, step)

    def to_select(
        self,
        step: RecipeStep,
        relation: exp.Expression,
        columns: list[str],
    ) -> exp.Select:
        return step_to_select(step, relation, columns)

    def preview(
        self,
        frame: pl.DataFrame,
        step: RecipeStep,
        *,
        key: list[str],
        limit: int,
    ) -> FixPreview:
        return build_preview(frame, step, key=key, limit=limit)


class ImputeNumericHandler(BaseFixHandler):
    fix_type = "impute_numeric"
    label = "Impute numeric"
    description = "Fill NULLs in a numeric column using mean, median, mode, zero, or constant."
    category = "completeness"
    params_schema: ClassVar[dict[str, Any]] = {
        "strategy": {"type": "string", "enum": ["mean", "median", "mode", "zero", "constant"]},
        "value": {"type": "number", "optional": True},
        "cast_policy": {"type": "string", "enum": ["float", "round"], "default": "float"},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        if column.row_count == 0 or column.null_count >= column.row_count:
            return False
        if _is_text_dtype(column.data_type):
            return False
        return _is_numeric_dtype(column.data_type) or column.semantic_type == SemanticType.NUMBER

    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        if not self.applicable(column):
            return {"applicable": False, "params": {}, "reason": "Column is not imputable numeric"}
        if column.skewness is not None and abs(column.skewness) > 1.0:
            return {
                "applicable": True,
                "params": {"strategy": "median"},
                "reason": f"Recommended median because |skewness| ({abs(column.skewness):.2f}) > 1",
            }
        return {
            "applicable": True,
            "params": {"strategy": "mean"},
            "reason": "Recommended mean for symmetric/low-skew numeric distribution",
        }

    @staticmethod
    def _resolve_value(col: ColumnProfile, strategy: str, params: dict[str, Any]) -> int | float:
        cast_policy = params.get("cast_policy", "float")
        if strategy == "zero":
            return 0
        if strategy == "constant":
            val = params.get("value")
            if not isinstance(val, (int, float)) or isinstance(val, bool):
                raise validation_error("Constant numeric imputation requires a numeric 'value'")
            return val
        if strategy == "mean":
            if col.mean is None:
                raise validation_error(f"Mean is unavailable for column {col.name!r}")
            return col.mean
        if strategy == "median":
            if col.median is None:
                raise validation_error(f"Median is unavailable for column {col.name!r}")
            return round(col.median) if cast_policy == "round" else col.median
        if strategy == "mode":
            candidates = [vc for vc in col.top_values if vc.value is not None]
            if not candidates:
                raise validation_error(f"Mode is unavailable for column {col.name!r}")
            best = min(candidates, key=lambda vc: (-vc.count, float(vc.value or 0)))
            parsed = float(best.value)  # type: ignore[arg-type]
            return int(parsed) if parsed.is_integer() else parsed
        raise validation_error(f"Unsupported impute_numeric strategy: {strategy!r}")

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        col = _find_col_profile(profile, step.column)
        if col is None:
            raise validation_error(f"Column {step.column!r} not found in profile")
        if step.params.get("is_key") or step.column in step.params.get("key_columns", []):
            raise validation_error(
                f"Cannot impute key column {step.column!r}",
                {"column": step.column},
            )
        if _is_text_dtype(col.data_type):
            raise validation_error(
                f"Column {step.column!r} is text; cast to numeric before imputing",
                {"column": step.column, "data_type": col.data_type},
            )
        if col.row_count == 0 or col.null_count >= col.row_count:
            raise validation_error(
                f"Cannot impute all-NULL column {step.column!r}",
                {"column": step.column},
            )

        strategy = step.params.get("strategy", "mean")
        resolved = self._resolve_value(col, strategy, step.params)
        return step.model_copy(update={"params": {**step.params, "resolved_value": resolved}})


class ImputeTextHandler(BaseFixHandler):
    fix_type = "impute_text"
    label = "Impute text"
    description = "Fill NULLs in a text column with mode, 'Not available', or a custom label."
    category = "completeness"
    params_schema: ClassVar[dict[str, Any]] = {
        "strategy": {"type": "string", "enum": ["not_available", "mode", "custom"]},
        "value": {"type": "string", "optional": True},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and _is_text_dtype(column.data_type)

    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        if not self.applicable(column):
            return {"applicable": False, "params": {}, "reason": "Column is not text"}
        return {
            "applicable": True,
            "params": {"strategy": "not_available"},
            "reason": "Use review-safe label 'Not available' for missing text values",
        }

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        col = _find_col_profile(profile, step.column)
        if col is None:
            raise validation_error(f"Column {step.column!r} not found in profile")
        if step.params.get("is_key") or step.column in step.params.get("key_columns", []):
            raise validation_error(f"Cannot impute key column {step.column!r}")

        strategy = step.params.get("strategy", "not_available")
        if strategy == "not_available":
            resolved = "Not available"
        elif strategy == "custom":
            val = step.params.get("value")
            if not isinstance(val, str):
                raise validation_error("Custom text imputation requires a string 'value'")
            resolved = val
        elif strategy == "mode":
            candidates = [vc for vc in col.top_values if vc.value is not None]
            if not candidates:
                raise validation_error(f"Cannot compute mode for all-NULL column {step.column!r}")
            best = min(candidates, key=lambda vc: (-vc.count, str(vc.value)))
            resolved = str(best.value)
        else:
            raise validation_error(f"Unsupported impute_text strategy: {strategy!r}")

        return step.model_copy(update={"params": {**step.params, "resolved_value": resolved}})


class ReplaceInvalidHandler(BaseFixHandler):
    fix_type = "replace_invalid"
    label = "Replace invalid values"
    description = "Replace rule-violating values with NULL or a safe label."
    category = "validity"
    params_schema: ClassVar[dict[str, Any]] = {
        "invalid_values": {"type": "array", "optional": True},
        "regex": {"type": "string", "optional": True},
        "invalid_regex": {"type": "string", "optional": True},
        "min": {"type": "number", "optional": True},
        "max": {"type": "number", "optional": True},
        "replacement": {"type": "string", "nullable": True, "default": None},
    }


class DropNullRowsHandler(BaseFixHandler):
    fix_type = "drop_null_rows"
    label = "Drop null rows"
    description = "Remove rows where target column(s) are NULL."
    category = "completeness"
    requires_column = False
    params_schema: ClassVar[dict[str, Any]] = {
        "columns": {"type": "array", "optional": True},
        "confirm_drop": {"type": "boolean", "default": False},
        "fk_referenced": {"type": "boolean", "default": False},
    }

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        target_cols: list[str] = step.params.get("columns") or (
            [step.column] if step.column else [c.name for c in profile.columns]
        )
        max_null_pct = 0.0
        for tc in target_cols:
            cp = _find_col_profile(profile, tc)
            if cp is not None and cp.row_count > 0:
                max_null_pct = max(max_null_pct, cp.null_pct)

        if max_null_pct > _MAX_DROP_PCT_NO_CONFIRM and not step.params.get("confirm_drop", False):
            raise validation_error(
                f"Dropping null rows would remove {max_null_pct:.1f}% (>5%) of rows; "
                "set confirm_drop=True to proceed",
                {"affected_pct": max_null_pct, "requires_confirmation": True},
            )

        warnings: list[str] = list(step.params.get("warnings", []))
        if step.params.get("fk_referenced", False):
            warnings.append(
                "Table is referenced by foreign keys; dropping rows may break references"
            )
        new_params = dict(step.params)
        if warnings:
            new_params["warnings"] = warnings
        return step.model_copy(update={"params": new_params})


class DedupeHandler(BaseFixHandler):
    fix_type = "dedupe"
    label = "Deduplicate rows"
    description = "Remove duplicate rows keeping first or last occurrence."
    category = "uniqueness"
    requires_column = False
    params_schema: ClassVar[dict[str, Any]] = {
        "subset": {"type": "array", "optional": True},
        "keep": {"type": "string", "enum": ["first", "last"], "default": "first"},
        "case_insensitive": {"type": "boolean", "default": False},
        "order_by": {"type": "array", "optional": True},
    }

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        keep = step.params.get("keep", "first")
        source_kind = step.params.get("source_kind")
        order_by = step.params.get("order_by") or []
        if source_kind == "postgresql" and keep in ("first", "last") and not order_by:
            raise validation_error(
                "Deduplication with keep='first'/'last' on PostgreSQL requires a row_key",
                {"keep": keep, "source_kind": source_kind},
            )
        return step


class TrimHandler(BaseFixHandler):
    fix_type = "trim"
    label = "Trim whitespace"
    description = "Remove leading and trailing whitespace from text values."
    category = "consistency"

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and _is_text_dtype(column.data_type)


class CollapseSpacesHandler(BaseFixHandler):
    fix_type = "collapse_spaces"
    label = "Collapse spaces"
    description = "Collapse runs of whitespace to a single space and trim ends."
    category = "consistency"

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and _is_text_dtype(column.data_type)


class ChangeCaseHandler(BaseFixHandler):
    fix_type = "change_case"
    label = "Change case"
    description = "Normalize text casing to lower, upper, or title case."
    category = "consistency"
    params_schema: ClassVar[dict[str, Any]] = {
        "case": {"type": "string", "enum": ["lower", "upper", "title"]}
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and _is_text_dtype(column.data_type)


class StandardizeCategoriesHandler(BaseFixHandler):
    fix_type = "standardize_categories"
    label = "Standardize categories"
    description = "Map variant category labels to canonical values."
    category = "consistency"
    params_schema: ClassVar[dict[str, Any]] = {
        "mapping": {"type": "object"},
        "case_insensitive": {"type": "boolean", "default": False},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return (
            column.row_count > 0
            and _is_text_dtype(column.data_type)
            and len(column.top_values) >= _MIN_CATEGORY_VARIANTS
        )

    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        if not self.applicable(column):
            return {"applicable": False, "params": {}, "reason": "No categorical variants"}

        # Group values by exact normalized form first, then fuzzy similarity >= 85
        sorted_vcs = sorted(
            [vc for vc in column.top_values if vc.value is not None],
            key=lambda vc: (-vc.count, str(vc.value)),
        )
        canonicals: list[str] = []
        mapping: dict[str, str] = {}
        for vc in sorted_vcs:
            raw = str(vc.value)
            norm = " ".join(raw.split()).lower()
            matched: str | None = None
            for canon in canonicals:
                canon_norm = " ".join(canon.split()).lower()
                if norm == canon_norm or fuzz.ratio(norm, canon_norm) >= _FUZZY_CATEGORY_THRESHOLD:
                    matched = canon
                    break
            if matched is None:
                canonicals.append(raw)
            elif raw != matched:
                mapping[raw] = matched

        return {
            "applicable": bool(mapping),
            "params": {"mapping": mapping},
            "reason": (
                f"Suggested {len(mapping)} category mapping(s) from case/space/fuzzy clusters"
                if mapping
                else "No similar category variants detected"
            ),
        }


class CastTypeHandler(BaseFixHandler):
    fix_type = "cast_type"
    label = "Cast type"
    description = "Cast column to int, float, bool, or str with locale and error policies."
    category = "validity"
    params_schema: ClassVar[dict[str, Any]] = {
        "target_type": {"type": "string", "enum": ["int", "float", "bool", "str"]},
        "on_error": {"type": "string", "enum": ["null", "fail", "keep"], "default": "null"},
        "locale": {"type": "string", "enum": ["auto", "us", "eu"], "default": "auto"},
    }

    def recommend(self, column: ColumnProfile) -> dict[str, Any]:
        if column.text_looks_numeric:
            return {
                "applicable": True,
                "params": {"target_type": "float", "on_error": "null"},
                "reason": "Text column appears to contain numeric values",
            }
        return {"applicable": True, "params": {"target_type": "str"}, "reason": ""}

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        target_type = step.params.get("target_type", "str")
        on_error = step.params.get("on_error", "null")
        if target_type not in ("int", "float", "bool", "str"):
            raise validation_error(f"Unsupported target_type: {target_type!r}")
        if on_error not in ("null", "fail", "keep"):
            raise validation_error(f"Unsupported on_error policy: {on_error!r}")

        col = _find_col_profile(profile, step.column)
        warnings: list[str] = list(step.params.get("warnings", []))
        if col is not None and target_type in ("int", "float"):
            has_leading_zeros = any(
                vc.value is not None
                and len(str(vc.value).strip()) > 1
                and str(vc.value).strip().startswith("0")
                and str(vc.value).strip()[1:].isdigit()
                for vc in col.top_values
            )
            if has_leading_zeros:
                warnings.append(
                    "Values contain leading zeros (e.g. IDs/postal codes) that will be lost"
                )
        new_params = dict(step.params)
        if warnings:
            new_params["warnings"] = warnings
        return step.model_copy(update={"params": new_params})


class StripSymbolsHandler(BaseFixHandler):
    fix_type = "strip_symbols"
    label = "Strip symbols"
    description = "Remove currency symbols and thousands separators from text."
    category = "consistency"
    params_schema: ClassVar[dict[str, Any]] = {
        "symbols": {"type": "array", "default": ["$", "€", "£", "¥", ","]}
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and (
            _is_text_dtype(column.data_type) or column.semantic_type == SemanticType.CURRENCY
        )


class ClipOutliersHandler(BaseFixHandler):
    fix_type = "clip_outliers"
    label = "Clip outliers"
    description = "Clamp numeric values to IQR, Z-score, or explicit bounds."
    category = "accuracy"
    params_schema: ClassVar[dict[str, Any]] = {
        "method": {"type": "string", "enum": ["iqr", "zscore", "bounds"], "default": "iqr"},
        "k": {"type": "number", "default": 1.5},
        "lower": {"type": "number", "optional": True},
        "upper": {"type": "number", "optional": True},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and _is_numeric_dtype(column.data_type)

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        col = _find_col_profile(profile, step.column)
        method = step.params.get("method", "iqr")
        k = float(step.params.get("k", 1.5))
        lower = step.params.get("lower")
        upper = step.params.get("upper")

        if method == "iqr" and (lower is None or upper is None):
            if col is None or col.p25 is None or col.p75 is None:
                raise validation_error("IQR clipping requires p25 and p75 in column profile")
            iqr = col.p75 - col.p25
            lower = col.p25 - k * iqr if lower is None else lower
            upper = col.p75 + k * iqr if upper is None else upper
        elif method == "zscore" and (lower is None or upper is None):
            if col is None or col.mean is None or col.std is None:
                raise validation_error("Z-score clipping requires mean and std in column profile")
            lower = col.mean - k * col.std if lower is None else lower
            upper = col.mean + k * col.std if upper is None else upper
        elif method == "bounds" and lower is None and upper is None:
            raise validation_error("Bounds clipping requires at least one of 'lower' or 'upper'")

        new_params = {**step.params, "lower": lower, "upper": upper}
        return step.model_copy(update={"params": new_params})


class NormalizeDatesHandler(BaseFixHandler):
    fix_type = "normalize_dates"
    label = "Normalize dates"
    description = "Parse mixed/two-digit/tz dates into a consistent format."
    category = "timeliness"
    params_schema: ClassVar[dict[str, Any]] = {
        "format": {"type": "string", "optional": True},
        "dayfirst": {"type": "boolean", "optional": True},
        "target_tz": {"type": "string", "default": "UTC"},
        "output_format": {"type": "string", "default": "%Y-%m-%d"},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and (
            _is_date_dtype(column.data_type)
            or column.text_looks_date
            or column.semantic_type == SemanticType.DATE
        )

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        col = _find_col_profile(profile, step.column)
        fmt = step.params.get("format")
        dayfirst = step.params.get("dayfirst")
        if col is not None and fmt is None and dayfirst is None:
            vals = [str(vc.value) for vc in col.top_values if vc.value is not None]
            inferred = detect_date_ambiguity(vals, dayfirst=dayfirst, fmt=fmt)
            if inferred is not None:
                return step.model_copy(update={"params": {**step.params, "dayfirst": inferred}})
        return step


class FillDatesHandler(BaseFixHandler):
    fix_type = "fill_dates"
    label = "Fill missing dates"
    description = "Fill NULL dates using a default date, forward-fill, or backward-fill."
    category = "completeness"
    params_schema: ClassVar[dict[str, Any]] = {
        "strategy": {"type": "string", "enum": ["default", "ffill", "bfill"]},
        "default_value": {"type": "string", "optional": True},
        "order_by": {"type": "array", "optional": True},
    }

    def applicable(self, column: ColumnProfile) -> bool:
        return column.row_count > 0 and (
            _is_date_dtype(column.data_type) or column.semantic_type == SemanticType.DATE
        )

    def resolve(self, step: RecipeStep, profile: TableProfile) -> RecipeStep:
        strategy = step.params.get("strategy", "default")
        if strategy == "default":
            default_val = step.params.get("default_value")
            if not default_val:
                raise validation_error(
                    "fill_dates with strategy='default' requires 'default_value'"
                )
            return step.model_copy(
                update={"params": {**step.params, "resolved_value": default_val}}
            )
        if strategy not in ("ffill", "bfill"):
            raise validation_error(f"Unsupported fill_dates strategy: {strategy!r}")
        return step


class FixHandlerRegistry:
    """Registry of all available ``BaseFixHandler`` instances."""

    def __init__(self) -> None:
        self._handlers: dict[str, BaseFixHandler] = {}

    def register(self, handler: BaseFixHandler) -> None:
        self._handlers[handler.fix_type] = handler

    def get(self, fix_type: str) -> BaseFixHandler:
        handler = self._handlers.get(fix_type)
        if handler is None:
            raise validation_error(f"Unknown fix_type: {fix_type!r}", {"fix_type": fix_type})
        return handler

    def has(self, fix_type: str) -> bool:
        return fix_type in self._handlers

    def list_types(self) -> set[str]:
        return set(self._handlers.keys())

    def list_metadata(self) -> list[HandlerMetadata]:
        return [h.metadata() for h in self._handlers.values()]

    def recommend_for_profile(self, profile: TableProfile) -> list[dict[str, Any]]:
        recommendations: list[dict[str, Any]] = []
        for col in profile.columns:
            for handler in self._handlers.values():
                if handler.requires_column and handler.applicable(col):
                    rec = handler.recommend(col)
                    if rec.get("applicable", False):
                        recommendations.append(
                            {
                                "column": col.name,
                                "fix_type": handler.fix_type,
                                "params": rec.get("params", {}),
                                "reason": rec.get("reason", ""),
                            }
                        )
        return recommendations

    def resolve_steps(self, steps: Sequence[RecipeStep], profile: TableProfile) -> list[RecipeStep]:
        return [self.get(s.fix_type).resolve(s, profile) for s in steps]


def default_registry() -> FixHandlerRegistry:
    """Create a ``FixHandlerRegistry`` populated with all 14 standard handlers."""
    reg = FixHandlerRegistry()
    for handler in (
        ImputeNumericHandler(),
        ImputeTextHandler(),
        ReplaceInvalidHandler(),
        DropNullRowsHandler(),
        DedupeHandler(),
        TrimHandler(),
        CollapseSpacesHandler(),
        ChangeCaseHandler(),
        StandardizeCategoriesHandler(),
        CastTypeHandler(),
        StripSymbolsHandler(),
        ClipOutliersHandler(),
        NormalizeDatesHandler(),
        FillDatesHandler(),
    ):
        reg.register(handler)
    return reg


def masked_columns_from_profile(profile: TableProfile, *, allow_raw_pii: bool = False) -> set[str]:
    """Return the set of column names whose values must be masked in previews."""
    if allow_raw_pii:
        return set()
    return {cp.name for cp in profile.columns if cp.semantic_type in _PII_SEMANTIC_TYPES}


__all__ = [
    "BaseFixHandler",
    "CastTypeHandler",
    "ChangeCaseHandler",
    "ClipOutliersHandler",
    "CollapseSpacesHandler",
    "DedupeHandler",
    "DropNullRowsHandler",
    "FillDatesHandler",
    "FixHandlerRegistry",
    "HandlerMetadata",
    "ImputeNumericHandler",
    "ImputeTextHandler",
    "NormalizeDatesHandler",
    "ReplaceInvalidHandler",
    "StandardizeCategoriesHandler",
    "StripSymbolsHandler",
    "TrimHandler",
    "build_preview",
    "default_registry",
    "mask_value",
    "masked_columns_from_profile",
]
