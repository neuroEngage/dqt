"""Privacy masking and k-anonymity helpers for sampled profile values."""

from __future__ import annotations

import re

from dq.contracts.enums import SemanticType
from dq.contracts.models import ValueCount

SENSITIVE_SEMANTIC_TYPES: frozenset[SemanticType] = frozenset(
    {SemanticType.EMAIL, SemanticType.PHONE, SemanticType.ID}
)


def mask_email(value: str) -> str:
    """Mask an email address as ``a***@d***.com``."""
    if "@" not in value:
        return "***"
    local, domain = value.split("@", 1)
    masked_local = f"{local[0]}***" if local else "***"
    if "." in domain:
        dom_name, tld = domain.rsplit(".", 1)
        masked_dom = f"{dom_name[0]}***" if dom_name else "***"
        return f"{masked_local}@{masked_dom}.{tld}"
    masked_dom = f"{domain[0]}***" if domain else "***"
    return f"{masked_local}@{masked_dom}"


_MIN_PHONE_DIGITS_TO_KEEP = 2
_PHONE_KEEP_DIGITS = 2
_MIN_ID_LEN = 2
_SHORT_ID_LEN = 4


def mask_phone(value: str) -> str:
    """Mask a phone number, keeping at most the last 2 digits."""
    digits = [ch for ch in value if ch.isdigit()]
    if len(digits) <= _MIN_PHONE_DIGITS_TO_KEEP:
        return "***"
    out: list[str] = []
    seen_digits = 0
    total_digits = len(digits)
    for ch in value:
        if ch.isdigit():
            seen_digits += 1
            if seen_digits <= total_digits - _PHONE_KEEP_DIGITS:
                out.append("*")
            else:
                out.append(ch)
        else:
            out.append(ch)
    return "".join(out)


def mask_id(value: str) -> str:
    """Mask an identifier while preserving length hint via first/last char."""
    stripped = value.strip()
    if len(stripped) <= _MIN_ID_LEN:
        return "***"
    if len(stripped) <= _SHORT_ID_LEN:
        return f"{stripped[0]}***"
    return f"{stripped[0]}***{stripped[-1]}"


def mask_value(value: str | None, semantic_type: SemanticType) -> str | None:
    """Mask a single value according to its semantic type."""
    if value is None:
        return None
    if semantic_type == SemanticType.EMAIL:
        return mask_email(value)
    if semantic_type == SemanticType.PHONE:
        return mask_phone(value)
    if semantic_type == SemanticType.ID:
        return mask_id(value)
    return value


def apply_privacy_to_top_values(
    top_values: list[ValueCount],
    semantic_type: SemanticType,
    *,
    allow_raw_pii: bool = False,
    k_anonymity_min: int = 5,
) -> list[ValueCount]:
    """Apply k-anonymity (hide counts < 5) and PII masking to top_values."""
    if allow_raw_pii or semantic_type not in SENSITIVE_SEMANTIC_TYPES:
        return list(top_values)

    masked_counts: dict[str | None, int] = {}
    for vc in top_values:
        if vc.value is not None and vc.count < k_anonymity_min:
            continue
        masked_val = mask_value(vc.value, semantic_type)
        masked_counts[masked_val] = masked_counts.get(masked_val, 0) + vc.count

    ordered = sorted(
        masked_counts.items(),
        key=lambda item: (-item[1], "" if item[0] is None else item[0]),
    )
    return [ValueCount(value=v, count=c) for v, c in ordered]


_DIGIT_RE = re.compile(r"\d")


__all__ = [
    "SENSITIVE_SEMANTIC_TYPES",
    "apply_privacy_to_top_values",
    "mask_email",
    "mask_id",
    "mask_phone",
    "mask_value",
]
