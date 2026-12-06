"""Streaming file ingestion, encoding/delimiter detection, and atomic Parquet conversion (T2.8)."""

from __future__ import annotations

import csv
import errno
import hashlib
import io
import json
import os
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import charset_normalizer
import fastexcel
import polars as pl

from dq.contracts.enums import ErrorCode
from dq.platform.errors import AppError
from dq.sources.domain.file_validation import (
    normalize_headers,
    sanitize_filename,
    validate_extension_and_magic,
)

_CHUNK_SIZE = 65_536
_MAGIC_SAMPLE_BYTES = 64
_EXCEL_MAX_UNCOMPRESSED_BYTES = 250 * 1024 * 1024
_EXCEL_MAX_COMPRESSION_RATIO = 100.0
_CANDIDATE_DELIMITERS = (",", "\t", ";", "|")


@dataclass(frozen=True, slots=True)
class IngestOptions:
    """Options controlling file parsing and limits."""

    max_upload_mb: int = 250
    max_excel_upload_mb: int = 50
    header_row: int = 1  # 1-based row index of header
    sheet_name: str | None = None
    sheet_index: int | None = None
    delimiter: str | None = None
    encoding: str | None = None


@dataclass(frozen=True, slots=True)
class IngestResult:
    """Metadata and Parquet location produced by file ingestion."""

    filename: str
    content_hash: str
    format: str
    size_bytes: int
    parquet_path: Path
    row_count: int
    column_count: int
    columns: list[str]
    encoding: str | None
    delimiter: str | None


def _handle_os_error(exc: OSError, context: str) -> AppError:
    if exc.errno == errno.ENOSPC:
        return AppError(
            ErrorCode.INTERNAL,
            "Insufficient disk space while processing uploaded file",
            {"context": context},
        )
    return AppError(
        ErrorCode.FILE_PARSE_FAILED,
        f"Failed to {context}: {exc.strerror or 'I/O error'}",
        {"context": context},
    )


def _stream_to_temp(
    chunks: Iterable[bytes],
    temp_dir: Path,
    max_bytes: int,
) -> tuple[Path, int, str, bytes, bytes]:
    """Stream chunks to a temp file while enforcing ``max_bytes`` and computing SHA-256."""
    hasher = hashlib.sha256()
    total_bytes = 0
    head = bytearray()
    tail = bytearray()

    fd, raw_path = tempfile.mkstemp(prefix="dq_upload_", dir=str(temp_dir))
    tmp_path = Path(raw_path)
    try:
        with os.fdopen(fd, "wb") as fh:
            for chunk in chunks:
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > max_bytes:
                    raise AppError(
                        ErrorCode.FILE_TOO_LARGE,
                        f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)} MB",
                        {"max_bytes": max_bytes},
                    )
                if len(head) < _MAGIC_SAMPLE_BYTES:
                    need = _MAGIC_SAMPLE_BYTES - len(head)
                    head.extend(chunk[:need])
                if len(chunk) >= _MAGIC_SAMPLE_BYTES:
                    tail = bytearray(chunk[-_MAGIC_SAMPLE_BYTES:])
                else:
                    tail.extend(chunk)
                    if len(tail) > _MAGIC_SAMPLE_BYTES:
                        del tail[: len(tail) - _MAGIC_SAMPLE_BYTES]
                hasher.update(chunk)
                fh.write(chunk)
        return tmp_path, total_bytes, hasher.hexdigest(), bytes(head), bytes(tail)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _detect_encoding(raw_bytes: bytes, explicit: str | None) -> str:
    if explicit:
        return explicit
    # Check BOMs first for deterministic UTF-16 / UTF-8-SIG handling
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return "utf-16"

    sample = raw_bytes[:131_072]
    match = charset_normalizer.from_bytes(sample).best()
    if match is None:
        return "utf-8"
    return match.encoding


def _decode_text(path: Path, explicit_encoding: str | None) -> tuple[str, str]:
    raw = path.read_bytes()
    if not raw or not raw.strip():
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "Uploaded file is empty")
    encoding = _detect_encoding(raw, explicit_encoding)
    try:
        text = raw.decode(encoding, errors="strict")
    except (UnicodeDecodeError, LookupError) as exc:
        raise AppError(
            ErrorCode.FILE_ENCODING_UNSUPPORTED,
            f"Could not decode file using encoding '{encoding}'",
            {"encoding": encoding},
        ) from exc
    if text.startswith("\ufeff"):
        text = text[1:]
    return text, encoding


def _sniff_delimiter(text: str, fmt: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    if fmt == "tsv":
        return "\t"
    sample_lines = [ln for ln in text.splitlines()[:20] if ln.strip()]
    sample = "\n".join(sample_lines)
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(_CANDIDATE_DELIMITERS))
        return dialect.delimiter
    except csv.Error:
        # Fallback: pick delimiter with highest consistent count on first line
        first = sample_lines[0] if sample_lines else ""
        best = ","
        best_count = 0
        for delim in _CANDIDATE_DELIMITERS:
            cnt = first.count(delim)
            if cnt > best_count:
                best = delim
                best_count = cnt
        return best


def _parse_delimited_as_text(
    text: str,
    *,
    delimiter: str,
    header_row: int,
) -> pl.DataFrame:
    if header_row < 1:
        raise AppError(ErrorCode.VALIDATION_ERROR, "header_row must be >= 1")

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = list(reader)
    if len(rows) < header_row:
        raise AppError(
            ErrorCode.FILE_PARSE_FAILED,
            f"File has fewer rows ({len(rows)}) than header_row ({header_row})",
        )

    raw_headers = rows[header_row - 1]
    if not raw_headers:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "Header row is empty")

    headers = normalize_headers(raw_headers)
    data_rows = rows[header_row:]
    width = len(headers)

    columns_data: list[list[str | None]] = [[] for _ in range(width)]
    for row in data_rows:
        # Handle ragged rows: pad short rows with None, truncate extra trailing cells
        for idx in range(width):
            val = row[idx] if idx < len(row) else None
            columns_data[idx].append(val if val != "" else None)

    series = [
        pl.Series(name=headers[idx], values=columns_data[idx], dtype=pl.Utf8)
        for idx in range(width)
    ]
    return pl.DataFrame(series)


def _check_xlsx_zip_bomb(path: Path) -> None:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            total_uncompressed = 0
            total_compressed = 0
            for info in zf.infolist():
                total_uncompressed += info.file_size
                total_compressed += max(info.compress_size, 1)
                if total_uncompressed > _EXCEL_MAX_UNCOMPRESSED_BYTES:
                    raise AppError(
                        ErrorCode.FILE_TOO_LARGE,
                        "Excel archive uncompressed size exceeds safety limit",
                        {"max_uncompressed_bytes": _EXCEL_MAX_UNCOMPRESSED_BYTES},
                    )
                if info.compress_size > 0:
                    ratio = info.file_size / info.compress_size
                    if ratio > _EXCEL_MAX_COMPRESSION_RATIO and info.file_size > 1024 * 1024:
                        raise AppError(
                            ErrorCode.FILE_TOO_LARGE,
                            "Excel archive compression ratio exceeds safety limit",
                            {"ratio": round(ratio, 1)},
                        )
    except zipfile.BadZipFile as exc:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "Invalid or corrupted .xlsx archive") from exc


def _parse_excel_as_text(path: Path, opts: IngestOptions) -> pl.DataFrame:
    _check_xlsx_zip_bomb(path)
    try:
        reader = fastexcel.read_excel(path)
    except Exception as exc:
        raise AppError(
            ErrorCode.FILE_PARSE_FAILED, f"Could not open Excel workbook: {exc}"
        ) from exc

    sheet_names = reader.sheet_names
    if not sheet_names:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "Excel workbook contains no sheets")

    target: str | int
    if opts.sheet_name is not None:
        if opts.sheet_name not in sheet_names:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Sheet '{opts.sheet_name}' not found in workbook",
                {"available_sheets": sheet_names},
            )
        target = opts.sheet_name
    elif opts.sheet_index is not None:
        if opts.sheet_index < 0 or opts.sheet_index >= len(sheet_names):
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                f"Sheet index {opts.sheet_index} out of range",
                {"available_sheets": sheet_names},
            )
        target = opts.sheet_index
    else:
        target = 0

    skip_rows = max(0, opts.header_row - 1)
    try:
        sheet = reader.load_sheet(
            target,
            header_row=skip_rows,
            dtypes="string",
        )
        df = sheet.to_polars()
    except Exception as exc:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, f"Failed to parse Excel sheet: {exc}") from exc

    if df.width == 0:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "Excel sheet contains no columns")

    new_names = normalize_headers(df.columns)
    if new_names != df.columns:
        df = df.rename(dict(zip(df.columns, new_names, strict=True)))
    return df.select([pl.col(c).cast(pl.Utf8) for c in df.columns])


def _stringify_cell(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (dict, list)):
        return json.dumps(val, ensure_ascii=False)
    return str(val)


def _parse_json_as_text(text: str, *, ndjson: bool) -> pl.DataFrame:
    try:
        if ndjson:
            records = [json.loads(ln) for ln in text.splitlines() if ln.strip()]
        else:
            parsed = json.loads(text)
            records = parsed if isinstance(parsed, list) else [parsed]
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, f"Invalid JSON: {exc.msg}") from exc

    if not records:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "JSON file contains no records")

    if not all(isinstance(r, dict) for r in records):
        raise AppError(
            ErrorCode.FILE_PARSE_FAILED,
            "JSON records must be objects",
        )

    raw_keys: list[str] = []
    seen: set[str] = set()
    for rec in records:
        for k in rec:
            ks = str(k)
            if ks not in seen:
                seen.add(ks)
                raw_keys.append(ks)

    if not raw_keys:
        raise AppError(ErrorCode.FILE_PARSE_FAILED, "JSON objects contain no fields")

    headers = normalize_headers(raw_keys)
    data = {
        headers[idx]: [_stringify_cell(rec.get(raw_keys[idx])) for rec in records]
        for idx in range(len(raw_keys))
    }
    return pl.DataFrame({k: pl.Series(k, v, dtype=pl.Utf8) for k, v in data.items()})


def _write_parquet_atomic(df: pl.DataFrame, target_path: Path) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(
        prefix=".parquet_tmp_", suffix=".parquet", dir=str(target_path.parent)
    )
    os.close(fd)
    tmp_path = Path(raw_tmp)
    try:
        df.write_parquet(tmp_path)
        os.replace(tmp_path, target_path)
    except OSError as exc:
        tmp_path.unlink(missing_ok=True)
        raise _handle_os_error(exc, "write Parquet file") from exc
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def ingest_file(
    *,
    filename: str,
    chunks: Iterable[bytes],
    output_dir: Path,
    upload_id: str,
    options: IngestOptions | None = None,
) -> IngestResult:
    """Stream an uploaded file, validate format/limits, parse as text, and write Parquet."""
    opts = options or IngestOptions()
    safe_name = sanitize_filename(filename)
    is_excel = safe_name.lower().endswith(".xlsx")
    max_mb = opts.max_excel_upload_mb if is_excel else opts.max_upload_mb
    max_bytes = max_mb * 1024 * 1024

    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        tmp_path, size_bytes, content_hash, head, tail = _stream_to_temp(
            chunks, output_dir, max_bytes
        )
    except OSError as exc:
        raise _handle_os_error(exc, "stream upload") from exc

    try:
        if size_bytes == 0:
            raise AppError(ErrorCode.FILE_PARSE_FAILED, "Uploaded file is empty")

        fmt = validate_extension_and_magic(safe_name, head, tail)
        encoding: str | None = None
        delimiter: str | None = None

        if fmt in {"csv", "tsv"}:
            text, encoding = _decode_text(tmp_path, opts.encoding)
            delimiter = _sniff_delimiter(text, fmt, opts.delimiter)
            df = _parse_delimited_as_text(text, delimiter=delimiter, header_row=opts.header_row)
        elif fmt == "xlsx":
            df = _parse_excel_as_text(tmp_path, opts)
        elif fmt in {"json", "ndjson"}:
            text, encoding = _decode_text(tmp_path, opts.encoding)
            df = _parse_json_as_text(text, ndjson=(fmt == "ndjson"))
        elif fmt == "parquet":
            try:
                df = pl.read_parquet(tmp_path)
            except Exception as exc:
                raise AppError(ErrorCode.FILE_PARSE_FAILED, f"Invalid Parquet file: {exc}") from exc
        else:
            raise AppError(ErrorCode.UNSUPPORTED_FORMAT, f"Unsupported format: {fmt}")

        parquet_path = output_dir / f"{upload_id}.parquet"
        _write_parquet_atomic(df, parquet_path)

        return IngestResult(
            filename=safe_name,
            content_hash=content_hash,
            format=fmt,
            size_bytes=size_bytes,
            parquet_path=parquet_path,
            row_count=df.height,
            column_count=df.width,
            columns=list(df.columns),
            encoding=encoding,
            delimiter=delimiter,
        )
    finally:
        tmp_path.unlink(missing_ok=True)
