"""Unit tests for semantic type detection, disguised nulls, and text patterns (T3.3, T3.4)."""

from __future__ import annotations

import pytest

from dq.contracts.enums import SemanticType
from dq.profiling.domain.disguised_nulls import (
    count_disguised_nulls,
    detect_text_patterns,
    has_leading_zero_integers,
    is_disguised_null,
)
from dq.profiling.domain.semantic import detect_semantic_type

pytestmark = pytest.mark.unit


def test_semantic_below_20_non_null_returns_unknown() -> None:
    vals = [f"user{i}@example.com" for i in range(19)]
    sem, conf = detect_semantic_type(vals)
    assert sem == SemanticType.UNKNOWN
    assert conf == 0.0


def test_semantic_all_supported_types() -> None:
    uuids = [f"123e4567-e89b-12d3-a456-4266141740{i:02d}" for i in range(25)]
    assert detect_semantic_type(uuids)[0] == SemanticType.UUID

    emails = [f"user{i}@example.com" for i in range(25)]
    assert detect_semantic_type(emails)[0] == SemanticType.EMAIL

    urls = [f"https://example.com/item/{i}" for i in range(25)]
    assert detect_semantic_type(urls)[0] == SemanticType.URL

    phones_us = [f"(415) 555-01{i:02d}" for i in range(25)]
    assert detect_semantic_type(phones_us, default_phone_region="US")[0] == SemanticType.PHONE

    phones_gb = [f"020 7946 01{i:02d}" for i in range(25)]
    assert detect_semantic_type(phones_gb, default_phone_region="GB")[0] == SemanticType.PHONE

    dates = [f"2024-01-{(i % 28) + 1:02d}" for i in range(25)]
    assert detect_semantic_type(dates)[0] == SemanticType.DATE

    postals = [f"{10000 + i}" for i in range(25)]
    assert detect_semantic_type(postals)[0] == SemanticType.POSTAL_CODE

    ids = [f"CUST-{i:06d}" for i in range(25)]
    assert detect_semantic_type(ids, column_name="customer_id")[0] == SemanticType.ID

    currencies = [f"${10 + i}.50" for i in range(25)]
    assert detect_semantic_type(currencies)[0] == SemanticType.CURRENCY

    countries = ["US", "GB", "IN", "DE", "FR"] * 5
    assert detect_semantic_type(countries)[0] == SemanticType.COUNTRY_CODE

    numbers = [f"{i * 1.5:.2f}" for i in range(25)]
    assert detect_semantic_type(numbers)[0] == SemanticType.NUMBER


def test_semantic_tie_precedence() -> None:
    # 5-digit postal code matches both POSTAL_CODE and NUMBER -> POSTAL_CODE wins
    postals = [f"{10001 + i}" for i in range(25)]
    assert detect_semantic_type(postals)[0] == SemanticType.POSTAL_CODE

    # Column named 'id' with UUID values -> UUID > ID
    uuids = [f"123e4567-e89b-12d3-a456-4266141740{i:02d}" for i in range(25)]
    assert detect_semantic_type(uuids, column_name="id")[0] == SemanticType.UUID


def test_disguised_nulls_configurable_placeholders() -> None:
    vals = ["Mumbai", "N/A", "na", "none", "-", "?", "", "   ", "TBD", None]
    assert count_disguised_nulls(vals) == 5
    assert count_disguised_nulls(vals, placeholders=("TBD",)) == 1
    assert is_disguised_null("TBD", placeholders=("tbd",)) is True
    assert is_disguised_null("   ") is False


def test_text_as_number_and_leading_zero_guard() -> None:
    plain_ints = [str(100 + i) for i in range(25)]
    res_int = detect_text_patterns(plain_ints)
    assert res_int.text_looks_numeric is True
    assert res_int.suggest_integer_cast is True
    assert res_int.has_leading_zeros is False

    leading_zero = [f"00{100 + i}" for i in range(25)]
    assert has_leading_zero_integers(leading_zero) is True
    res_lz = detect_text_patterns(leading_zero)
    assert res_lz.text_looks_numeric is True
    assert res_lz.has_leading_zeros is True
    assert res_lz.suggest_integer_cast is False

    dates = [f"2024-02-{(i % 28) + 1:02d}" for i in range(25)]
    res_date = detect_text_patterns(dates)
    assert res_date.text_looks_date is True
    assert res_date.text_looks_numeric is False
