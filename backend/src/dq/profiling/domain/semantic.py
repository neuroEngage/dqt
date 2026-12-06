"""Pure semantic type detection for profiled columns."""

from __future__ import annotations

import re
from collections.abc import Sequence

import phonenumbers

from dq.contracts.enums import SemanticType

# Precedence on tie: uuid > email > url > phone > date > postal > id
SEMANTIC_PRECEDENCE: tuple[SemanticType, ...] = (
    SemanticType.UUID,
    SemanticType.EMAIL,
    SemanticType.URL,
    SemanticType.PHONE,
    SemanticType.DATE,
    SemanticType.POSTAL_CODE,
    SemanticType.ID,
    SemanticType.CURRENCY,
    SemanticType.COUNTRY_CODE,
    SemanticType.NUMBER,
)

_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_URL_RE = re.compile(r"^https?://[^\s/$.?#].[^\s]*$", re.IGNORECASE)
_DATE_RE = re.compile(
    r"^(?:"
    r"\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?)?"
    r"|\d{2}/\d{2}/\d{4}"
    r"|\d{4}\.\d{2}\.\d{2}"
    r"|\d{2}-\d{2}-\d{4}"
    r")$"
)
_POSTAL_RE = re.compile(
    r"^(?:"
    r"\d{5}(?:-\d{4})?"
    r"|\d{6}"
    r"|[A-Z]{1,2}\d[A-Z\d]?\s?\d[A-Z]{2}"
    r"|[A-Z]\d[A-Z]\s?\d[A-Z]\d"
    r")$",
    re.IGNORECASE,
)
_ID_RE = re.compile(r"^[A-Za-z]{1,10}[-_]\d{2,}$")
_CURRENCY_RE = re.compile(r"^(?:[-+]?[\$€£¥₹]\s*[\d,]+(?:\.\d+)?|\([\$€£¥₹]\s*[\d,]+(?:\.\d+)?\))$")
_NUMBER_RE = re.compile(
    r"^(?:[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\))$"
)

_ISO_COUNTRY_CODES: frozenset[str] = frozenset(
    {
        "AD",
        "AE",
        "AF",
        "AG",
        "AI",
        "AL",
        "AM",
        "AO",
        "AQ",
        "AR",
        "AS",
        "AT",
        "AU",
        "AW",
        "AX",
        "AZ",
        "BA",
        "BB",
        "BD",
        "BE",
        "BF",
        "BG",
        "BH",
        "BI",
        "BJ",
        "BL",
        "BM",
        "BN",
        "BO",
        "BQ",
        "BR",
        "BS",
        "BT",
        "BV",
        "BW",
        "BY",
        "BZ",
        "CA",
        "CC",
        "CD",
        "CF",
        "CG",
        "CH",
        "CI",
        "CK",
        "CL",
        "CM",
        "CN",
        "CO",
        "CR",
        "CU",
        "CV",
        "CW",
        "CX",
        "CY",
        "CZ",
        "DE",
        "DJ",
        "DK",
        "DM",
        "DO",
        "DZ",
        "EC",
        "EE",
        "EG",
        "EH",
        "ER",
        "ES",
        "ET",
        "FI",
        "FJ",
        "FK",
        "FM",
        "FO",
        "FR",
        "GA",
        "GB",
        "GD",
        "GE",
        "GF",
        "GG",
        "GH",
        "GI",
        "GL",
        "GM",
        "GN",
        "GP",
        "GQ",
        "GR",
        "GS",
        "GT",
        "GU",
        "GW",
        "GY",
        "HK",
        "HM",
        "HN",
        "HR",
        "HT",
        "HU",
        "ID",
        "IE",
        "IL",
        "IM",
        "IN",
        "IO",
        "IQ",
        "IR",
        "IS",
        "IT",
        "JE",
        "JM",
        "JO",
        "JP",
        "KE",
        "KG",
        "KH",
        "KI",
        "KM",
        "KN",
        "KP",
        "KR",
        "KW",
        "KY",
        "KZ",
        "LA",
        "LB",
        "LC",
        "LI",
        "LK",
        "LR",
        "LS",
        "LT",
        "LU",
        "LV",
        "LY",
        "MA",
        "MC",
        "MD",
        "ME",
        "MF",
        "MG",
        "MH",
        "MK",
        "ML",
        "MM",
        "MN",
        "MO",
        "MP",
        "MQ",
        "MR",
        "MS",
        "MT",
        "MU",
        "MV",
        "MW",
        "MX",
        "MY",
        "MZ",
        "NA",
        "NC",
        "NE",
        "NF",
        "NG",
        "NI",
        "NL",
        "NO",
        "NP",
        "NR",
        "NU",
        "NZ",
        "OM",
        "PA",
        "PE",
        "PF",
        "PG",
        "PH",
        "PK",
        "PL",
        "PM",
        "PN",
        "PR",
        "PS",
        "PT",
        "PW",
        "PY",
        "QA",
        "RE",
        "RO",
        "RS",
        "RU",
        "RW",
        "SA",
        "SB",
        "SC",
        "SD",
        "SE",
        "SG",
        "SH",
        "SI",
        "SJ",
        "SK",
        "SL",
        "SM",
        "SN",
        "SO",
        "SR",
        "SS",
        "ST",
        "SV",
        "SX",
        "SY",
        "SZ",
        "TC",
        "TD",
        "TF",
        "TG",
        "TH",
        "TJ",
        "TK",
        "TL",
        "TM",
        "TN",
        "TO",
        "TR",
        "TT",
        "TV",
        "TW",
        "TZ",
        "UA",
        "UG",
        "UM",
        "US",
        "UY",
        "UZ",
        "VA",
        "VC",
        "VE",
        "VG",
        "VI",
        "VN",
        "VU",
        "WF",
        "WS",
        "YE",
        "YT",
        "ZA",
        "ZM",
        "ZW",
    }
)


_MIN_PHONE_DIGITS = 7
_MIN_UNFORMATTED_PHONE_DIGITS = 10
_MIN_ID_LEN = 2
_MAX_ID_LEN = 64


def _is_phone(value: str, default_region: str) -> bool:
    digits = [c for c in value if c.isdigit()]
    if len(digits) < _MIN_PHONE_DIGITS:
        return False
    if not (
        "+" in value
        or "-" in value
        or "(" in value
        or " " in value
        or len(digits) >= _MIN_UNFORMATTED_PHONE_DIGITS
    ):
        return False
    try:
        parsed = phonenumbers.parse(value, default_region)
    except phonenumbers.NumberParseException:
        return False
    return phonenumbers.is_possible_number(parsed)


def _is_id(value: str, column_name: str | None) -> bool:
    if _ID_RE.match(value):
        return True
    if column_name:
        lower = column_name.lower()
        if (lower == "id" or lower.endswith("_id")) and any(c.isdigit() for c in value):
            return _MIN_ID_LEN <= len(value) <= _MAX_ID_LEN and " " not in value
    return False


def _count_semantic_matches(
    non_null: list[str],
    column_name: str | None,
    default_phone_region: str,
) -> dict[SemanticType, int]:
    regex_checks: tuple[tuple[SemanticType, re.Pattern[str]], ...] = (
        (SemanticType.UUID, _UUID_RE),
        (SemanticType.EMAIL, _EMAIL_RE),
        (SemanticType.URL, _URL_RE),
        (SemanticType.DATE, _DATE_RE),
        (SemanticType.POSTAL_CODE, _POSTAL_RE),
        (SemanticType.CURRENCY, _CURRENCY_RE),
        (SemanticType.NUMBER, _NUMBER_RE),
    )
    matchers: dict[SemanticType, int] = dict.fromkeys(SEMANTIC_PRECEDENCE, 0)
    for val in non_null:
        for sem_type, pattern in regex_checks:
            if pattern.match(val):
                matchers[sem_type] += 1
        if _is_phone(val, default_phone_region):
            matchers[SemanticType.PHONE] += 1
        if _is_id(val, column_name):
            matchers[SemanticType.ID] += 1
        if val in _ISO_COUNTRY_CODES:
            matchers[SemanticType.COUNTRY_CODE] += 1
    return matchers


def detect_semantic_type(
    values: Sequence[str | None],
    *,
    column_name: str | None = None,
    physical_dtype: str | None = None,
    default_phone_region: str = "US",
    min_non_null: int = 20,
    confidence_threshold: float = 0.95,
) -> tuple[SemanticType, float]:
    """Detect the semantic type and confidence (coverage) for a column sample.

    Rules (ARCHITECTURE section 6):
    - Requires at least ``min_non_null`` (default 20) non-null values; otherwise
      returns ``(SemanticType.UNKNOWN, 0.0)``.
    - A semantic type matches when >= ``confidence_threshold`` (default 0.95) of
      non-null values fit.
    - Precedence on tie: uuid > email > url > phone > date > postal > id.
    """
    non_null = [v.strip() for v in values if v is not None and v.strip() != ""]
    total = len(non_null)
    if total < min_non_null:
        return SemanticType.UNKNOWN, 0.0

    dtype_lower = (physical_dtype or "").lower()
    if any(tok in dtype_lower for tok in ("int", "float", "decimal", "uint")):
        return SemanticType.NUMBER, 1.0
    if "date" in dtype_lower or "time" in dtype_lower:
        return SemanticType.DATE, 1.0
    if "bool" in dtype_lower:
        return SemanticType.UNKNOWN, 0.0

    matchers = _count_semantic_matches(non_null, column_name, default_phone_region)

    best_type: SemanticType | None = None
    best_conf = 0.0
    for sem_type in SEMANTIC_PRECEDENCE:
        conf = matchers[sem_type] / total
        if conf >= confidence_threshold and conf > best_conf:
            best_type = sem_type
            best_conf = conf

    if best_type is not None:
        return best_type, best_conf

    return SemanticType.TEXT, 1.0


__all__ = [
    "SEMANTIC_PRECEDENCE",
    "detect_semantic_type",
]
