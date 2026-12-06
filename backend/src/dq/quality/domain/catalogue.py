"""Built-in rule catalogue and fuzzy duplicate detection (T4.4).

Pure domain logic: no database, HTTP, or IO dependencies.
"""

from __future__ import annotations

from typing import Any

import polars as pl
from rapidfuzz import fuzz

from dq.contracts.enums import Dimension, PredicateOp, SemanticType, Severity
from dq.contracts.models import ColumnProfile, Predicate, Relationship, RuleSpec, TableProfile
from dq.platform.hashing import sha256_text

# Pragmatic regexes compatible with both Python re, Rust-regex, and POSIX/ARE.
EMAIL_REGEX = r'^([^@\s"]+|"[^"]+")@[^@\s.]+\.[^@\s]+$'
PHONE_E164_PRAGMATIC_REGEX = r"^\+?[0-9][0-9\-\s().]{6,18}[0-9]$"
URL_REGEX = r"^https?://[^\s/$.?#].[^\s]*$"
UUID_REGEX = r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"

_MIN_CASE_CARDINALITY = 2
_MAX_CASE_CARDINALITY = 50
_MIN_OUTLIER_SAMPLES = 20

_NON_NEGATIVE_HINTS = (
    "amount",
    "price",
    "total",
    "cost",
    "balance",
    "qty",
    "quantity",
    "count",
    "age",
    "fee",
    "revenue",
    "salary",
)

_TEXT_DTYPES = ("str", "utf8", "string", "varchar", "text", "char")
_NUMERIC_DTYPES = ("int", "uint", "float", "decimal", "numeric", "double", "real", "bigint")
_DATE_DTYPES = ("date", "datetime", "timestamp")


def _stable_rule_id(rule_code: str, columns: list[str]) -> str:
    key = f"{rule_code}:{','.join(columns)}"
    return f"builtin_{sha256_text(key)[:16]}"


def _is_text_col(col: ColumnProfile) -> bool:
    dt = col.data_type.lower()
    return any(t in dt for t in _TEXT_DTYPES) or col.semantic_type in (
        SemanticType.EMAIL,
        SemanticType.PHONE,
        SemanticType.URL,
        SemanticType.UUID,
        SemanticType.TEXT,
        SemanticType.POSTAL_CODE,
        SemanticType.COUNTRY_CODE,
    )


def _is_numeric_col(col: ColumnProfile) -> bool:
    dt = col.data_type.lower()
    return any(t in dt for t in _NUMERIC_DTYPES) or col.semantic_type in (
        SemanticType.NUMBER,
        SemanticType.CURRENCY,
    )


def _is_date_col(col: ColumnProfile) -> bool:
    dt = col.data_type.lower()
    return any(t in dt for t in _DATE_DTYPES) or col.semantic_type == SemanticType.DATE


def _make_rule(
    *,
    rule_code: str,
    name: str,
    dimension: Dimension,
    columns: list[str],
    predicate: Predicate,
    severity: Severity = Severity.MEDIUM,
    warn_pct: float = 0.1,
    fail_pct: float = 1.0,
    description: str = "",
) -> RuleSpec:
    return RuleSpec(
        rule_id=_stable_rule_id(rule_code, columns),
        rule_code=rule_code,
        name=name,
        dimension=dimension,
        columns=columns,
        predicate=predicate,
        severity=severity,
        warn_pct=warn_pct,
        fail_pct=fail_pct,
        enabled=True,
        builtin=True,
        description=description,
    )


class DefaultRuleCatalogue:
    """Built-in deterministic ``RuleCatalogue`` driven by ``TableProfile`` and FKs."""

    def __init__(self, *, max_age_days: int = 3650) -> None:
        self._max_age_days = max_age_days

    def rules_for(  # noqa: PLR0912
        self,
        profile: TableProfile,
        relationships: list[Relationship],
    ) -> list[RuleSpec]:
        """Generate applicable built-in rules for ``profile`` and ``relationships``."""
        rules: list[RuleSpec] = []

        for col in profile.columns:
            c = col.name
            is_all_null = col.row_count > 0 and col.null_count == col.row_count

            # Completeness
            if is_all_null:
                rules.append(
                    _make_rule(
                        rule_code="ALL_NULL_01",
                        name=f"{c} is completely null",
                        dimension=Dimension.COMPLETENESS,
                        columns=[c],
                        predicate=Predicate(op=PredicateOp.NOT_NULL, column=c),
                        severity=Severity.HIGH,
                        warn_pct=0.0,
                        fail_pct=0.0,
                        description="Column has 100% null values.",
                    )
                )
            elif col.null_count > 0 or col.semantic_type in (SemanticType.ID, SemanticType.UUID):
                rules.append(
                    _make_rule(
                        rule_code="NOT_NULL_01",
                        name=f"{c} is not null",
                        dimension=Dimension.COMPLETENESS,
                        columns=[c],
                        predicate=Predicate(op=PredicateOp.NOT_NULL, column=c),
                        severity=(
                            Severity.HIGH
                            if col.semantic_type in (SemanticType.ID, SemanticType.UUID)
                            else Severity.MEDIUM
                        ),
                        description=f"Checks that '{c}' does not contain NULL values.",
                    )
                )

            if _is_text_col(col) and col.blank_count > 0:
                rules.append(
                    _make_rule(
                        rule_code="NOT_BLANK_01",
                        name=f"{c} is not blank",
                        dimension=Dimension.COMPLETENESS,
                        columns=[c],
                        predicate=Predicate(op=PredicateOp.NOT_BLANK, column=c),
                        severity=Severity.MEDIUM,
                        description=f"Checks that '{c}' is not empty or whitespace-only.",
                    )
                )

            if _is_text_col(col) and col.placeholder_count > 0:
                rules.append(
                    _make_rule(
                        rule_code="NOT_PLACEHOLDER_01",
                        name=f"{c} has no disguised nulls",
                        dimension=Dimension.COMPLETENESS,
                        columns=[c],
                        predicate=Predicate(op=PredicateOp.NOT_PLACEHOLDER, column=c),
                        severity=Severity.MEDIUM,
                        description=f"Flags placeholder strings like N/A, -, ? in '{c}'.",
                    )
                )

            # Validity (semantic types)
            if col.semantic_type == SemanticType.EMAIL:
                rules.append(
                    _make_rule(
                        rule_code="EMAIL_FORMAT_02",
                        name=f"{c} valid email format",
                        dimension=Dimension.VALIDITY,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.MATCHES_REGEX,
                            column=c,
                            args={"pattern": EMAIL_REGEX},
                        ),
                        severity=Severity.HIGH,
                        description=f"Validates email structure in '{c}'.",
                    )
                )
            elif col.semantic_type == SemanticType.PHONE:
                rules.append(
                    _make_rule(
                        rule_code="PHONE_FORMAT_01",
                        name=f"{c} valid phone format",
                        dimension=Dimension.VALIDITY,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.MATCHES_REGEX,
                            column=c,
                            args={
                                "pattern": PHONE_E164_PRAGMATIC_REGEX,
                                "reason": "Invalid phone format",
                            },
                        ),
                        severity=Severity.MEDIUM,
                        description=f"Validates phone number format in '{c}'.",
                    )
                )
            elif col.semantic_type == SemanticType.URL:
                rules.append(
                    _make_rule(
                        rule_code="URL_FORMAT_01",
                        name=f"{c} valid URL format",
                        dimension=Dimension.VALIDITY,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.MATCHES_REGEX,
                            column=c,
                            args={"pattern": URL_REGEX, "reason": "Invalid URL format"},
                        ),
                        severity=Severity.MEDIUM,
                        description=f"Validates HTTP/HTTPS URL format in '{c}'.",
                    )
                )
            elif col.semantic_type == SemanticType.UUID:
                rules.append(
                    _make_rule(
                        rule_code="UUID_FORMAT_01",
                        name=f"{c} valid UUID format",
                        dimension=Dimension.VALIDITY,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.MATCHES_REGEX,
                            column=c,
                            args={"pattern": UUID_REGEX, "reason": "Invalid UUID format"},
                        ),
                        severity=Severity.HIGH,
                        description=f"Validates UUID format in '{c}'.",
                    )
                )

            # Uniqueness (ID/UUID columns)
            if col.semantic_type in (SemanticType.ID, SemanticType.UUID):
                rules.append(
                    _make_rule(
                        rule_code="UNIQUE_ID_01",
                        name=f"{c} is unique",
                        dimension=Dimension.UNIQUENESS,
                        columns=[c],
                        predicate=Predicate(op=PredicateOp.UNIQUE, column=c),
                        severity=Severity.CRITICAL,
                        fail_pct=0.0,
                        description=f"Checks that non-null values in '{c}' are unique.",
                    )
                )

            # Consistency (low-cardinality text casing)
            if (
                _is_text_col(col)
                and col.semantic_type
                not in (SemanticType.EMAIL, SemanticType.URL, SemanticType.UUID)
                and col.distinct_count is not None
                and _MIN_CASE_CARDINALITY <= col.distinct_count <= _MAX_CASE_CARDINALITY
            ):
                rules.append(
                    _make_rule(
                        rule_code="CASE_CONSISTENT_01",
                        name=f"{c} consistent casing",
                        dimension=Dimension.CONSISTENCY,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.CASE_CONSISTENT,
                            column=c,
                            args={"mode": "dominant"},
                        ),
                        severity=Severity.LOW,
                        description=f"Checks consistent text casing in '{c}'.",
                    )
                )

            # Accuracy (non-negative + IQR outliers)
            if _is_numeric_col(col):
                lower_name = c.lower()
                if any(hint in lower_name for hint in _NON_NEGATIVE_HINTS):
                    rules.append(
                        _make_rule(
                            rule_code="NON_NEGATIVE_01",
                            name=f"{c} is non-negative",
                            dimension=Dimension.ACCURACY,
                            columns=[c],
                            predicate=Predicate(
                                op=PredicateOp.BETWEEN,
                                column=c,
                                args={"min": 0},
                            ),
                            severity=Severity.HIGH,
                            fail_pct=0.0,
                            description=f"Checks that '{c}' is >= 0.",
                        )
                    )
                non_null = col.row_count - col.null_count
                if non_null >= _MIN_OUTLIER_SAMPLES:
                    rules.append(
                        _make_rule(
                            rule_code="OUTLIER_IQR_01",
                            name=f"{c} within IQR bounds",
                            dimension=Dimension.ACCURACY,
                            columns=[c],
                            predicate=Predicate(
                                op=PredicateOp.NOT_OUTLIER_IQR,
                                column=c,
                                args={"k": 1.5, "min_samples": 20},
                            ),
                            severity=Severity.LOW,
                            warn_pct=1.0,
                            fail_pct=5.0,
                            description=f"Flags statistical IQR outliers in '{c}'.",
                        )
                    )

            # Timeliness (dates)
            if _is_date_col(col):
                rules.append(
                    _make_rule(
                        rule_code="NOT_FUTURE_01",
                        name=f"{c} not in the future",
                        dimension=Dimension.TIMELINESS,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.NOT_FUTURE,
                            column=c,
                            args={"grace_seconds": 0},
                        ),
                        severity=Severity.HIGH,
                        fail_pct=0.0,
                        description=f"Checks that '{c}' does not contain future dates.",
                    )
                )
                rules.append(
                    _make_rule(
                        rule_code="WITHIN_AGE_01",
                        name=f"{c} within {self._max_age_days} days",
                        dimension=Dimension.TIMELINESS,
                        columns=[c],
                        predicate=Predicate(
                            op=PredicateOp.WITHIN_AGE,
                            column=c,
                            args={"max_days": self._max_age_days},
                        ),
                        severity=Severity.LOW,
                        warn_pct=1.0,
                        fail_pct=10.0,
                        description=(
                            f"Checks that '{c}' is not older than {self._max_age_days} days."
                        ),
                    )
                )

        # Table-level exact duplicate rows
        all_cols = [col.name for col in profile.columns]
        if all_cols:
            rules.append(
                _make_rule(
                    rule_code="NO_DUPLICATE_ROWS_01",
                    name="No exact duplicate rows",
                    dimension=Dimension.UNIQUENESS,
                    columns=all_cols,
                    predicate=Predicate(
                        op=PredicateOp.NO_DUPLICATE_ROWS,
                        args={"columns": all_cols},
                    ),
                    severity=Severity.MEDIUM,
                    description="Checks for exact duplicate rows across all columns.",
                )
            )

        # Referential integrity from relationships
        for rel in relationships:
            if not rel.from_columns or not rel.to_columns:
                continue
            rules.append(
                _make_rule(
                    rule_code="FK_EXISTS_01",
                    name=f"FK {','.join(rel.from_columns)} -> {rel.to_table}",
                    dimension=Dimension.CONSISTENCY,
                    columns=list(rel.from_columns),
                    predicate=Predicate(
                        op=PredicateOp.FK_EXISTS,
                        args={
                            "columns": list(rel.from_columns),
                            "ref_table": rel.to_table,
                            "ref_columns": list(rel.to_columns),
                        },
                    ),
                    severity=Severity.HIGH if not rel.inferred else Severity.MEDIUM,
                    fail_pct=0.0 if not rel.inferred else 5.0,
                    description=(
                        f"Checks referential integrity from {rel.from_table} to {rel.to_table}."
                    ),
                )
            )

        return rules


def find_fuzzy_duplicates(
    df: pl.DataFrame,
    columns: list[str],
    *,
    threshold: float = 88.0,
    limit: int = 100,
    max_scan_rows: int = 500,
) -> list[dict[str, Any]]:
    """Detect near-duplicate rows on a file/sample using ``rapidfuzz``.

    Returns pairs flagged with ``status='review'`` and similarity score.
    """
    min_rows_for_pair = 2
    if df.height < min_rows_for_pair or not columns:
        return []
    sample_df = df.head(max_scan_rows)
    records = sample_df.select(columns).to_dicts()
    texts = [" ".join(str(r.get(c, "") or "").strip() for c in columns).strip() for r in records]

    matches: list[dict[str, Any]] = []
    n = len(texts)
    for i in range(n):
        if not texts[i]:
            continue
        for j in range(i + 1, n):
            if not texts[j] or texts[i] == texts[j]:
                continue
            score = fuzz.token_sort_ratio(texts[i], texts[j])
            if score >= threshold:
                matches.append(
                    {
                        "row_a": i + 1,
                        "row_b": j + 1,
                        "value_a": texts[i],
                        "value_b": texts[j],
                        "similarity": round(float(score), 2),
                        "status": "review",
                    }
                )
                if len(matches) >= limit:
                    return matches
    return matches
