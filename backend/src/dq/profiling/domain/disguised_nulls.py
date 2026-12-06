"""Pure disguised-null and text-as-number/date detectors."""

from __future__ import annotations

import re
from collections.abc import Sequence

from dq.contracts.models import DTO
from dq.profiling.domain.stats import DEFAULT_PLACEHOLDERS

_NUMERIC_TEXT_RE = re.compile(
    r"^(?:"
    r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"|[-+]?[\$€£¥₹]\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
    r"|\((?:[\$€£¥₹]\s*)?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\)"
    r")$"
)
_LEADING_ZERO_INT_RE = re.compile(r"^0\d+$")
_DATE_TEXT_RE = re.compile(
    r"^(?:"
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{2}/\d{2}/\d{4}"
    r"|\d{4}\.\d{2}\.\d{2}"
    r"|\d{2}-\d{2}-\d{4}"
    r")$"
)


class TextPatternResult(DTO):
    """Result of scanning a text column for disguised numbers and dates."""

    text_looks_numeric: bool = False
    text_looks_date: bool = False
    suggest_integer_cast: bool = False
    has_leading_zeros: bool = False


def normalize_placeholders(placeholders: Sequence[str] = DEFAULT_PLACEHOLDERS) -> frozenset[str]:
    """Return a normalized lowercase set of non-empty placeholder tokens."""
    return frozenset(p.strip().lower() for p in placeholders if p.strip() != "")


def is_disguised_null(
    value: str | None,
    placeholders: Sequence[str] = DEFAULT_PLACEHOLDERS,
) -> bool:
    """Return True when a non-null, non-blank string matches a configured placeholder."""
    if value is None:
        return False
    stripped = value.strip()
    if stripped == "":
        return False
    norm = normalize_placeholders(placeholders)
    return stripped.lower() in norm


def count_disguised_nulls(
    values: Sequence[str | None],
    placeholders: Sequence[str] = DEFAULT_PLACEHOLDERS,
) -> int:
    """Count disguised-null values in a sequence of strings."""
    norm = normalize_placeholders(placeholders)
    count = 0
    for val in values:
        if val is None:
            continue
        stripped = val.strip()
        if stripped != "" and stripped.lower() in norm:
            count += 1
    return count


def has_leading_zero_integers(values: Sequence[str | None]) -> bool:
    """Return True if any non-null value is a multi-digit integer with a leading zero."""
    for val in values:
        if val is None:
            continue
        stripped = val.strip()
        if _LEADING_ZERO_INT_RE.match(stripped):
            return True
    return False


def detect_text_patterns(
    values: Sequence[str | None],
    *,
    placeholders: Sequence[str] = DEFAULT_PLACEHOLDERS,
    min_non_null: int = 20,
    confidence_threshold: float = 0.95,
) -> TextPatternResult:
    """Detect whether a text column stores numbers or dates.

    Values with leading zeros (e.g. ``"00123"``) are never suggested for integer cast.
    """
    norm_placeholders = normalize_placeholders(placeholders)
    cleaned: list[str] = []
    for val in values:
        if val is None:
            continue
        stripped = val.strip()
        if stripped == "" or stripped.lower() in norm_placeholders:
            continue
        cleaned.append(stripped)

    total = len(cleaned)
    if total < min_non_null:
        return TextPatternResult()

    num_matches = 0
    date_matches = 0
    leading_zeros = False
    all_int_like = True

    for item in cleaned:
        if _NUMERIC_TEXT_RE.match(item):
            num_matches += 1
            if _LEADING_ZERO_INT_RE.match(item):
                leading_zeros = True
            if "." in item or "(" in item or any(c in item for c in "$€£¥₹,"):
                all_int_like = False
        else:
            all_int_like = False

        if _DATE_TEXT_RE.match(item):
            date_matches += 1

    looks_numeric = (num_matches / total) >= confidence_threshold
    looks_date = (date_matches / total) >= confidence_threshold
    suggest_int = looks_numeric and all_int_like and not leading_zeros

    return TextPatternResult(
        text_looks_numeric=looks_numeric,
        text_looks_date=looks_date,
        suggest_integer_cast=suggest_int,
        has_leading_zeros=leading_zeros,
    )


__all__ = [
    "TextPatternResult",
    "count_disguised_nulls",
    "detect_text_patterns",
    "has_leading_zero_integers",
    "is_disguised_null",
    "normalize_placeholders",
]
