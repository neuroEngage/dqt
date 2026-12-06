"""Export/materialize dataset versions to Parquet/CSV and sandbox-schema stub."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Literal, Protocol, runtime_checkable

import polars as pl
import pyarrow.parquet as pq  # type: ignore[import-untyped]

from dq.contracts.enums import ErrorCode, SourceKind
from dq.contracts.models import DatasetRef
from dq.contracts.ports import DatasetReader, ProgressReporter
from dq.platform.errors import AppError, validation_error
from dq.remediation.domain.polars_ops import compile_recipe_polars

DEFAULT_MAX_EXPORT_BYTES = 100 * 1024 * 1024  # 100 MiB
DEFAULT_CHUNK_ROWS = 50_000


class ExportResult:
    """Result metadata of an atomic version export."""

    def __init__(self, path: Path, format: str, rows: int, size_bytes: int) -> None:
        self.path = path
        self.format = format
        self.rows = rows
        self.size_bytes = size_bytes


def _check_export_guards(
    tmp_path: Path,
    max_bytes: int,
    processed: int,
    total_rows: int,
    progress: ProgressReporter | None,
) -> None:
    if tmp_path.stat().st_size > max_bytes:
        raise AppError(
            ErrorCode.FILE_TOO_LARGE,
            f"Export exceeds size cap of {max_bytes} bytes",
            {"max_bytes": max_bytes},
        )
    if progress is not None:
        pct = min(100.0, 100.0 * processed / total_rows)
        progress.report(pct, f"Exported {processed}/{total_rows}")


def _write_parquet_chunked(
    df: pl.DataFrame,
    tmp_path: Path,
    *,
    chunk_rows: int,
    max_bytes: int,
    progress: ProgressReporter | None,
) -> None:
    total_rows = df.height
    if total_rows == 0:
        df.write_parquet(tmp_path)
        return
    writer: pq.ParquetWriter | None = None
    try:
        for start in range(0, total_rows, chunk_rows):
            if progress is not None and progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Export cancelled")
            chunk = df.slice(start, chunk_rows)
            arrow_tbl = chunk.to_arrow()
            if writer is None:
                writer = pq.ParquetWriter(str(tmp_path), arrow_tbl.schema)
            writer.write_table(arrow_tbl)
            _check_export_guards(tmp_path, max_bytes, start + chunk.height, total_rows, progress)
    finally:
        if writer is not None:
            writer.close()


def _write_csv_chunked(
    df: pl.DataFrame,
    tmp_path: Path,
    *,
    chunk_rows: int,
    max_bytes: int,
    progress: ProgressReporter | None,
) -> None:
    total_rows = df.height
    with tmp_path.open("wb") as fh:
        if total_rows == 0:
            df.write_csv(fh)
            return
        for start in range(0, total_rows, chunk_rows):
            if progress is not None and progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Export cancelled")
            chunk = df.slice(start, chunk_rows)
            chunk.write_csv(fh, include_header=(start == 0))
            fh.flush()
            _check_export_guards(tmp_path, max_bytes, start + chunk.height, total_rows, progress)


def export_version(
    reader: DatasetReader,
    ref: DatasetRef,
    output_path: Path,
    *,
    fmt: Literal["parquet", "csv"] = "parquet",
    max_bytes: int = DEFAULT_MAX_EXPORT_BYTES,
    chunk_rows: int = DEFAULT_CHUNK_ROWS,
    progress: ProgressReporter | None = None,
) -> ExportResult:
    """Materialize a versioned ``DatasetRef`` to Parquet or CSV atomically.

    Streams rows in chunks, enforces ``max_bytes`` size cap, and writes via a
    temporary file in the destination directory before atomically renaming.
    """
    if fmt not in ("parquet", "csv"):
        raise AppError(
            ErrorCode.UNSUPPORTED_FORMAT,
            f"Unsupported export format: {fmt!r}",
            {"format": fmt},
        )
    if max_bytes <= 0:
        raise validation_error("max_bytes must be positive")
    if chunk_rows <= 0:
        raise validation_error("chunk_rows must be positive")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    if ref.kind == SourceKind.FILE:
        lf = reader.scan(ref)
        if ref.recipe and ref.recipe.steps:
            lf = compile_recipe_polars(lf, ref.recipe)
        df = lf.collect()
    else:
        df = reader.sample(ref, None, 1_000_000, 42)
        if ref.recipe and ref.recipe.steps:
            df = compile_recipe_polars(df.lazy(), ref.recipe).collect()

    fd, tmp_name = tempfile.mkstemp(
        prefix=".dq_export_",
        suffix=f".{fmt}",
        dir=str(output_path.parent),
    )
    os.close(fd)
    tmp_path = Path(tmp_name)

    try:
        if fmt == "parquet":
            _write_parquet_chunked(
                df, tmp_path, chunk_rows=chunk_rows, max_bytes=max_bytes, progress=progress
            )
        else:
            _write_csv_chunked(
                df, tmp_path, chunk_rows=chunk_rows, max_bytes=max_bytes, progress=progress
            )
        size_bytes = tmp_path.stat().st_size
        if size_bytes > max_bytes:
            raise AppError(
                ErrorCode.FILE_TOO_LARGE,
                f"Export exceeds size cap of {max_bytes} bytes",
                {"max_bytes": max_bytes, "size_bytes": size_bytes},
            )
        os.replace(tmp_path, output_path)
        return ExportResult(path=output_path, format=fmt, rows=df.height, size_bytes=size_bytes)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


@runtime_checkable
class SandboxWriter(Protocol):
    """Interface for writing materialized versions to a sandbox database schema."""

    def write_version(self, ref: DatasetRef, *, schema: str, table: str) -> None: ...


class DisabledSandboxWriter:
    """Sandbox-schema write is disabled by default and always raises a clear error."""

    def write_version(self, ref: DatasetRef, *, schema: str, table: str) -> None:
        raise AppError(
            ErrorCode.FORBIDDEN,
            "Sandbox schema write is not enabled",
            {"schema": schema, "table": table, "dataset_id": ref.dataset_id},
        )
