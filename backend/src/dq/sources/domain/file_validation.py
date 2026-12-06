"""Pure file validation, path sanitization, and header normalization helpers."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError

ALLOWED_EXTENSIONS = frozenset(
    {".csv", ".tsv", ".txt", ".xlsx", ".json", ".ndjson", ".jsonl", ".parquet"}
)

_ZIP_MAGIC = b"PK\x03\x04"
_PARQUET_MAGIC = b"PAR1"
_DISALLOWED_TEXT_MAGICS = (
    b"\x7fELF",  # ELF executable
    b"MZ",  # PE/DOS executable
    b"%PDF-",  # PDF
    b"\x89PNG",  # PNG
    b"\xff\xd8\xff",  # JPEG
    b"GIF8",  # GIF
    b"\x1f\x8b",  # gzip
    b"PK\x03\x04",  # zip (not allowed for csv/json)
)


def sanitize_filename(filename: str) -> str:
    """Sanitize an uploaded filename against path traversal while preserving unicode.

    Edge cases:
    - Strips directory components (``../../etc/passwd`` -> ``passwd``).
    - Replaces Windows backslashes and null bytes.
    - Rejects empty or dot-only filenames.
    """
    cleaned = filename.replace("\x00", "").replace("\\", "/").strip()
    name = PurePosixPath(cleaned).name.strip()
    # Remove any leading dots/spaces that could hide files or traverse
    name = re.sub(r"^\.+", "", name).strip()
    if not name or name in {".", ".."}:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Invalid filename")
    return name


def validate_extension_and_magic(filename: str, head: bytes, tail: bytes = b"") -> str:
    """Validate file extension AND magic bytes, returning normalized format name.

    Returns one of: ``csv``, ``tsv``, ``xlsx``, ``json``, ``ndjson``, ``parquet``.
    Raises ``UNSUPPORTED_FORMAT`` on extension/magic mismatch or unknown format.
    """
    safe_name = sanitize_filename(filename)
    ext = PurePosixPath(safe_name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise AppError(
            ErrorCode.UNSUPPORTED_FORMAT,
            f"Unsupported file extension: {ext or '(none)'}",
            {"extension": ext},
        )

    if ext == ".xlsx":
        if not head.startswith(_ZIP_MAGIC):
            raise AppError(
                ErrorCode.UNSUPPORTED_FORMAT,
                "File extension is .xlsx but magic bytes do not match a valid OOXML archive",
                {"extension": ext},
            )
        return "xlsx"

    if ext == ".parquet":
        if not head.startswith(_PARQUET_MAGIC) or (tail and not tail.endswith(_PARQUET_MAGIC)):
            raise AppError(
                ErrorCode.UNSUPPORTED_FORMAT,
                "File extension is .parquet but magic bytes do not match Parquet format",
                {"extension": ext},
            )
        return "parquet"

    # Text-based formats: csv, tsv, txt, json, ndjson, jsonl
    for bad_magic in _DISALLOWED_TEXT_MAGICS:
        if head.startswith(bad_magic):
            raise AppError(
                ErrorCode.UNSUPPORTED_FORMAT,
                f"File content does not match text format {ext}",
                {"extension": ext},
            )

    if ext == ".tsv":
        return "tsv"
    if ext == ".json":
        return "json"
    if ext in {".ndjson", ".jsonl"}:
        return "ndjson"
    return "csv"


def normalize_headers(raw_headers: list[str]) -> list[str]:
    """Normalize column headers: replace empty/whitespace with ``col``, deduplicate with ``_2``.

    Edge cases:
    - Empty or whitespace-only headers become ``col`` (or ``col_2``, ``col_3`` if repeated).
    - Duplicate headers get ``_2``, ``_3``, ... suffixes.
    - Guarantees unique, non-empty column names.
    """
    counts: dict[str, int] = {}
    used: set[str] = set()
    result: list[str] = []

    for raw in raw_headers:
        base = raw.strip() if raw and raw.strip() else "col"
        candidate = base
        if candidate in used:
            n = counts.get(base, 1) + 1
            while f"{base}_{n}" in used:
                n += 1
            counts[base] = n
            candidate = f"{base}_{n}"
        else:
            counts[base] = 1
        used.add(candidate)
        result.append(candidate)

    return result
