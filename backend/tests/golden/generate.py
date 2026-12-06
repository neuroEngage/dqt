"""Deterministic golden dataset generator for DQ Workbench tests (T10.1)."""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
from pathlib import Path
from typing import Any

import polars as pl

_DISGUISED_NULLS = ["N/A", "na", "none", "-", "?", "", "   "]
_CITY_VARIANTS = ["Mumbai", "mumbai", "MUMBAI ", "Delhi", "delhi", "Bengaluru"]
_UNICODE_NAMES = ["José García", "Müller Hans", "李明", "Øystein Ås", "Fatima Al-Zahra"]


def _build_customers(  # noqa: PLR0912, PLR0915
    rows: int, rng: random.Random, expected: dict[str, int]
) -> tuple[pl.DataFrame, list[str], int]:
    cust_ids: list[str] = []
    names: list[str] = []
    emails: list[str | None] = []
    cities: list[str | None] = []
    postal_codes: list[str | None] = []
    signup_dates: list[str | None] = []
    scores: list[float | None] = []

    for i in range(rows):
        cid = f"CUST-{i:06d}"
        name = f"Customer {i}"
        email: str | None = f"user{i}@example.com"
        city: str | None = rng.choice(["Mumbai", "Delhi", "Bengaluru", "Chennai"])
        postal: str | None = f"{10000 + (i % 89999)}"
        sdate: str | None = f"2024-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}"
        score: float | None = round(rng.uniform(10.0, 99.0), 2)

        if i % 50 == 1:
            email = f"user{i}example.com"
            expected["invalid_emails_missing_at"] += 1
        elif i % 50 == 2:
            email = f"user{i}@bad"
            expected["invalid_emails_bad_domain"] += 1
        elif i % 50 == 3:
            email = f"user {i}@example.com"
            expected["invalid_emails_spaces"] += 1

        if i % 40 == 4:
            city = _DISGUISED_NULLS[i % len(_DISGUISED_NULLS)]
            expected["disguised_nulls_city"] += 1
        elif i % 25 == 5:
            city = _CITY_VARIANTS[i % 3]
            expected["mixed_case_mumbai"] += 1

        if i % 60 == 6:
            name = f"  {name}  "
            expected["trailing_leading_whitespace_names"] += 1
        elif i % 60 == 7:
            name = _UNICODE_NAMES[i % len(_UNICODE_NAMES)]
            expected["unicode_names"] += 1
        elif i % 200 == 8:
            name = "X" * 500
            expected["very_long_strings"] += 1

        if i % 30 == 9:
            postal = f"00{(i % 900) + 100}"
            expected["leading_zero_postal"] += 1

        if i % 35 == 10:
            fmt = i % 3
            if fmt == 0:
                sdate = f"{(i % 28) + 1:02d}/{(i % 12) + 1:02d}/2024"
            elif fmt == 1:
                sdate = f"2024.{(i % 12) + 1:02d}.{(i % 28) + 1:02d}"
            else:
                sdate = f"{(i % 12) + 1:02d}-{(i % 28) + 1:02d}-2024"
            expected["dates_text_3_formats"] += 1
        elif i % 100 == 11:
            sdate = "2099-12-31"
            expected["future_dates"] += 1

        if i % 150 == 12:
            score = float("nan")
            expected["nan_values"] += 1
        elif i % 150 == 13:
            score = float("inf")
            expected["inf_values"] += 1

        cust_ids.append(cid)
        names.append(name)
        emails.append(email)
        cities.append(city)
        postal_codes.append(postal)
        signup_dates.append(sdate)
        scores.append(score)

    dup_count = max(2, rows // 250)
    for k in range(dup_count):
        idx = rows - 1 - k
        cust_ids[idx] = cust_ids[0]
        names[idx] = names[0]
        emails[idx] = emails[0]
        cities[idx] = cities[0]
        postal_codes[idx] = postal_codes[0]
        signup_dates[idx] = signup_dates[0]
        scores[idx] = scores[0]
        expected["exact_duplicate_customers"] += 1
        expected["duplicate_customer_ids"] += 1

    near_idx = rows - dup_count - 1
    names[near_idx] = f"{names[0]}."
    emails[near_idx] = emails[0]
    cities[near_idx] = cities[0]
    expected["near_duplicate_customers"] += 1

    recount_nan = sum(1 for s in scores if s is not None and math.isnan(s))
    recount_inf = sum(1 for s in scores if s is not None and math.isinf(s))
    assert recount_nan == expected["nan_values"]
    assert recount_inf == expected["inf_values"]

    df = pl.DataFrame(
        {
            "customer_id": cust_ids,
            "name": names,
            "email": emails,
            "city": cities,
            "postal_code": postal_codes,
            "signup_date": signup_dates,
            "score": scores,
            "status": ["ACTIVE"] * rows,
            "notes": [None] * rows,
        }
    )
    return df, cust_ids, dup_count


def _build_orders(
    rows: int,
    rng: random.Random,
    cust_ids: list[str],
    dup_count: int,
    expected: dict[str, int],
) -> tuple[pl.DataFrame, list[str]]:
    order_ids: list[str] = []
    order_cust_ids: list[str] = []
    amounts_num: list[float] = []
    amounts_text: list[str] = []

    for i in range(rows):
        oid = f"ORD-{i:06d}"
        ocid = cust_ids[i % (rows - dup_count)]
        amt = round(rng.uniform(10.0, 500.0), 2)
        amt_txt = f"{amt:.2f}"

        if i % 80 == 1:
            ocid = f"CUST-ORPHAN-{i}"
            expected["orphan_order_customer_fks"] += 1

        if i % 70 == 2:
            amt = -round(rng.uniform(5.0, 200.0), 2)
            expected["negative_order_totals"] += 1
        elif i % 120 == 3:
            amt = 999_999.99
            expected["outlier_order_totals"] += 1

        if i % 20 == 4:
            style = i % 4
            if style == 0:
                amt_txt = f"${amt:,.2f}"
            elif style == 1:
                amt_txt = f"({abs(amt):.2f})"
            elif style == 2:
                amt_txt = f"{amt * 10:,.2f}"
            else:
                amt_txt = f"00{int(abs(amt))}"
            expected["numbers_as_text"] += 1

        order_ids.append(oid)
        order_cust_ids.append(ocid)
        amounts_num.append(amt)
        amounts_text.append(amt_txt)

    valid_cust_set = set(cust_ids)
    assert (
        sum(1 for c in order_cust_ids if c not in valid_cust_set)
        == expected["orphan_order_customer_fks"]
    )
    assert sum(1 for a in amounts_num if a < 0) == expected["negative_order_totals"]

    df = pl.DataFrame(
        {
            "order_id": order_ids,
            "customer_id": order_cust_ids,
            "amount": amounts_num,
            "amount_text": amounts_text,
        }
    )
    return df, order_ids


def generate_golden_data(
    output_dir: Path | None = None,
    *,
    rows: int = 5000,
    seed: int = 42,
) -> tuple[dict[str, pl.DataFrame], dict[str, Any]]:
    """Generate deterministic messy customers, orders, and payments frames + manifest."""
    if rows < 100:
        raise ValueError("rows must be at least 100")

    rng = random.Random(seed)
    expected: dict[str, int] = {
        "customers_rows": rows,
        "orders_rows": rows,
        "payments_rows": rows,
        "invalid_emails_missing_at": 0,
        "invalid_emails_bad_domain": 0,
        "invalid_emails_spaces": 0,
        "disguised_nulls_city": 0,
        "mixed_case_mumbai": 0,
        "exact_duplicate_customers": 0,
        "near_duplicate_customers": 0,
        "duplicate_customer_ids": 0,
        "trailing_leading_whitespace_names": 0,
        "unicode_names": 0,
        "very_long_strings": 0,
        "leading_zero_postal": 0,
        "dates_text_3_formats": 0,
        "future_dates": 0,
        "nan_values": 0,
        "inf_values": 0,
        "negative_order_totals": 0,
        "outlier_order_totals": 0,
        "numbers_as_text": 0,
        "orphan_order_customer_fks": 0,
    }

    customers_df, cust_ids, dup_count = _build_customers(rows, rng, expected)
    orders_df, order_ids = _build_orders(rows, rng, cust_ids, dup_count, expected)
    payments_df = pl.DataFrame(
        {
            "payment_id": [f"PAY-{i:06d}" for i in range(rows)],
            "order_id": order_ids,
            "method": [rng.choice(["card", "upi", "bank_transfer"]) for _ in range(rows)],
        }
    )

    frames = {"customers": customers_df, "orders": orders_df, "payments": payments_df}
    manifest = {"seed": seed, "rows": rows, "expected": expected}

    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        for tbl_name, df in frames.items():
            csv_path = output_dir / f"{tbl_name}.csv"
            with csv_path.open("w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(df.columns)
                for row in df.iter_rows():
                    writer.writerow(["" if v is None else v for v in row])
        (output_dir / "expected.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    return frames, manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate golden test datasets")
    parser.add_argument("--rows", type=int, default=5000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=Path(__file__).parent / "data")
    args = parser.parse_args()
    generate_golden_data(args.out, rows=args.rows, seed=args.seed)


if __name__ == "__main__":
    main()
