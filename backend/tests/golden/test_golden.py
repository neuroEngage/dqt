"""Tests for the golden dataset generator (T10.1)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.golden.generate import generate_golden_data


@pytest.mark.unit
def test_golden_generator_is_byte_identical_for_same_seed(tmp_path: Path) -> None:
    dir_a = tmp_path / "run_a"
    dir_b = tmp_path / "run_b"
    generate_golden_data(dir_a, rows=300, seed=123)
    generate_golden_data(dir_b, rows=300, seed=123)

    for fname in ("customers.csv", "orders.csv", "payments.csv", "expected.json"):
        assert (dir_a / fname).read_bytes() == (dir_b / fname).read_bytes()


@pytest.mark.unit
def test_golden_manifest_and_synthetic_only(tmp_path: Path) -> None:
    out = tmp_path / "golden"
    frames, manifest = generate_golden_data(out, rows=500, seed=42)
    assert frames["customers"].height == 500
    assert frames["orders"].height == 500
    assert frames["payments"].height == 500

    loaded = json.loads((out / "expected.json").read_text(encoding="utf-8"))
    assert loaded == manifest
    assert loaded["expected"]["invalid_emails_missing_at"] > 0
    assert loaded["expected"]["orphan_order_customer_fks"] > 0
    # Synthetic emails only
    emails = [e for e in frames["customers"]["email"].to_list() if e and "@" in e]
    assert all(e.endswith("@example.com") or e.endswith("@bad") for e in emails)
