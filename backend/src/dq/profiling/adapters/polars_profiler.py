"""Polars-based ProfileEngine adapter for file datasets and sampled frames."""

from __future__ import annotations

import math
import time
from datetime import date, datetime
from typing import Any

import polars as pl

from dq.contracts.enums import ErrorCode, SemanticType
from dq.contracts.models import (
    ColumnProfile,
    DatasetRef,
    HistogramBin,
    SamplingPolicy,
    TableProfile,
)
from dq.contracts.ports import Clock, DatasetReader, ProgressReporter
from dq.platform.clock import SystemClock
from dq.platform.errors import AppError, validation_error
from dq.profiling.domain.disguised_nulls import (
    detect_text_patterns,
    normalize_placeholders,
)
from dq.profiling.domain.masking import apply_privacy_to_top_values
from dq.profiling.domain.semantic import detect_semantic_type
from dq.profiling.domain.stats import (
    ProfilingConfig,
    compute_histogram,
    compute_top_k,
    format_numeric_bound,
    normalize_negative_zero,
)

_NUMERIC_DTYPES: tuple[type[pl.DataType], ...] = (
    pl.Int8,
    pl.Int16,
    pl.Int32,
    pl.Int64,
    pl.Int128,
    pl.UInt8,
    pl.UInt16,
    pl.UInt32,
    pl.UInt64,
    pl.Float32,
    pl.Float64,
    pl.Decimal,
)
_FLOAT_DTYPES: tuple[type[pl.DataType], ...] = (pl.Float32, pl.Float64)
_TEMPORAL_DTYPES: tuple[type[pl.DataType], ...] = (pl.Date, pl.Datetime, pl.Time)
_STRING_DTYPES: tuple[type[pl.DataType], ...] = (pl.String, pl.Utf8, pl.Categorical)
_COMPLEX_DTYPES: tuple[type[pl.DataType], ...] = (
    pl.Struct,
    pl.List,
    pl.Array,
    pl.Object,
    pl.Binary,
)


def _is_dtype(dtype: pl.DataType, group: tuple[type[pl.DataType], ...]) -> bool:
    return isinstance(dtype, group) or dtype in group


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    fv = float(val)
    if not math.isfinite(fv):
        return None
    return normalize_negative_zero(fv)


def _format_temporal(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    return str(val)


class PolarsProfiler:
    """Lazy Polars profiler implementing ``ProfileEngine``."""

    def __init__(
        self,
        reader: DatasetReader,
        *,
        config: ProfilingConfig | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._reader = reader
        self._config = config or ProfilingConfig()
        self._clock = clock or SystemClock()

    def profile(
        self,
        ref: DatasetRef,
        *,
        columns: list[str] | None = None,
        sampling: SamplingPolicy,
        progress: ProgressReporter,
    ) -> TableProfile:
        """Profile a dataset using lazy Polars aggregations."""
        started = time.perf_counter()
        lf = self._reader.scan(ref)
        schema = lf.collect_schema()

        target_cols = list(schema.names()) if columns is None else list(columns)
        missing = [c for c in target_cols if c not in schema]
        if missing:
            raise validation_error(
                f"Unknown columns requested for profiling: {', '.join(missing)}",
                {"missing_columns": missing},
            )

        if progress.cancelled():
            raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled before start")

        row_count = int(lf.select(pl.len()).collect().item())
        is_estimated = False
        sample_pct: float | None = None

        if row_count > sampling.max_exact_rows and row_count > 0:
            is_estimated = True
            sample_n = min(sampling.target_sample_rows, row_count)
            sample_pct = 100.0 * sample_n / row_count
            df_full = lf.select(target_cols).collect()
            lf_work = df_full.sample(n=sample_n, seed=sampling.seed, shuffle=True).lazy()
        else:
            lf_work = lf.select(target_cols)

        if row_count == 0 or not target_cols:
            empty_profiles = [
                ColumnProfile(name=col, data_type=str(schema[col]), row_count=0)
                for col in target_cols
            ]
            progress.report(100.0, f"{len(target_cols)} of {len(target_cols)} columns")
            return TableProfile(
                dataset_id=ref.dataset_id,
                version_id=ref.version_id,
                row_count=0,
                is_estimated=False,
                sample_pct=None,
                columns=empty_profiles,
                duration_s=time.perf_counter() - started,
                created_at=self._clock.now(),
            )

        norm_placeholders = sorted(normalize_placeholders(self._config.placeholders))
        col_profiles: list[ColumnProfile] = []
        total_cols = len(target_cols)
        processed = 0

        for start in range(0, total_cols, self._config.chunk_size):
            if progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled")
            chunk_cols = target_cols[start : start + self._config.chunk_size]
            agg_row = self._run_chunk_aggregations(lf_work, chunk_cols, schema, norm_placeholders)

            for col in chunk_cols:
                if progress.cancelled():
                    raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled")
                dtype = schema[col]
                col_profile = self._build_column_profile(lf_work, col, dtype, agg_row)
                col_profiles.append(col_profile)
                processed += 1
                pct = 100.0 * processed / total_cols
                progress.report(pct, f"{processed} of {total_cols} columns")

        return TableProfile(
            dataset_id=ref.dataset_id,
            version_id=ref.version_id,
            row_count=row_count,
            is_estimated=is_estimated,
            sample_pct=sample_pct,
            columns=col_profiles,
            duration_s=time.perf_counter() - started,
            created_at=self._clock.now(),
        )

    def _run_chunk_aggregations(
        self,
        lf: pl.LazyFrame,
        cols: list[str],
        schema: pl.Schema,
        norm_placeholders: list[str],
    ) -> dict[str, Any]:
        exprs: list[pl.Expr] = [pl.len().alias("__row_count")]
        for idx, col in enumerate(cols):
            dtype = schema[col]
            prefix = f"__c{idx}_"
            c_expr = pl.col(col)
            exprs.append(c_expr.null_count().alias(f"{prefix}nulls"))

            if _is_dtype(dtype, _COMPLEX_DTYPES):
                continue

            exprs.append(c_expr.drop_nulls().n_unique().alias(f"{prefix}distinct"))

            if _is_dtype(dtype, _NUMERIC_DTYPES):
                finite = (
                    c_expr.filter(c_expr.is_finite())
                    if _is_dtype(dtype, _FLOAT_DTYPES)
                    else c_expr.drop_nulls()
                )
                if _is_dtype(dtype, _FLOAT_DTYPES):
                    exprs.append(c_expr.is_nan().sum().alias(f"{prefix}nans"))
                    exprs.append(c_expr.is_infinite().sum().alias(f"{prefix}infs"))
                exprs.extend(
                    [
                        finite.min().alias(f"{prefix}min"),
                        finite.max().alias(f"{prefix}max"),
                        finite.mean().alias(f"{prefix}mean"),
                        finite.median().alias(f"{prefix}median"),
                        finite.std().alias(f"{prefix}std"),
                        finite.quantile(0.25, interpolation="linear").alias(f"{prefix}p25"),
                        finite.quantile(0.75, interpolation="linear").alias(f"{prefix}p75"),
                        finite.quantile(0.95, interpolation="linear").alias(f"{prefix}p95"),
                        finite.skew(bias=False).alias(f"{prefix}skew"),
                    ]
                )
            elif _is_dtype(dtype, _TEMPORAL_DTYPES):
                non_null = c_expr.drop_nulls()
                exprs.extend(
                    [
                        non_null.min().alias(f"{prefix}min"),
                        non_null.max().alias(f"{prefix}max"),
                    ]
                )
            elif _is_dtype(dtype, _STRING_DTYPES):
                s_expr = c_expr.cast(pl.String)
                stripped = s_expr.str.strip_chars()
                is_blank = s_expr.is_not_null() & (stripped == "")
                is_ph = (
                    s_expr.is_not_null()
                    & (stripped != "")
                    & stripped.str.to_lowercase().is_in(norm_placeholders)
                )
                lengths = s_expr.drop_nulls().str.len_chars()
                exprs.extend(
                    [
                        is_blank.sum().alias(f"{prefix}blanks"),
                        is_ph.sum().alias(f"{prefix}placeholders"),
                        lengths.min().alias(f"{prefix}min_len"),
                        lengths.max().alias(f"{prefix}max_len"),
                        s_expr.drop_nulls().min().alias(f"{prefix}min"),
                        s_expr.drop_nulls().max().alias(f"{prefix}max"),
                    ]
                )

        row_df = lf.select(exprs).collect()
        raw = row_df.to_dicts()[0]
        # Map index prefix back to column name for easy lookup
        mapped: dict[str, Any] = {"__row_count": raw["__row_count"]}
        for idx, col in enumerate(cols):
            prefix = f"__c{idx}_"
            for key, val in raw.items():
                if key.startswith(prefix):
                    mapped[f"{col}::{key[len(prefix) :]}"] = val
        return mapped

    def _build_column_profile(
        self,
        lf: pl.LazyFrame,
        col: str,
        dtype: pl.DataType,
        agg: dict[str, Any],
    ) -> ColumnProfile:
        row_count = int(agg["__row_count"])
        null_count = int(agg.get(f"{col}::nulls") or 0)

        if _is_dtype(dtype, _COMPLEX_DTYPES):
            return ColumnProfile(
                name=col,
                data_type=str(dtype),
                semantic_type=SemanticType.UNKNOWN,
                semantic_confidence=0.0,
                row_count=row_count,
                null_count=null_count,
            )

        distinct_count = int(agg.get(f"{col}::distinct") or 0)

        if dtype == pl.Boolean:
            top_raw = self._collect_top_k(lf, col)
            top_vals = compute_top_k(
                top_raw,
                k=self._config.top_k,
                long_threshold=self._config.long_string_threshold,
                truncate_to=self._config.long_string_truncate,
            )
            return ColumnProfile(
                name=col,
                data_type=str(dtype),
                semantic_type=SemanticType.UNKNOWN,
                semantic_confidence=0.0,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                top_values=top_vals,
            )

        if _is_dtype(dtype, _NUMERIC_DTYPES):
            return self._build_numeric_profile(
                lf,
                col,
                dtype=dtype,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                agg=agg,
            )

        if _is_dtype(dtype, _TEMPORAL_DTYPES):
            non_null_count = row_count - null_count
            sem_type = (
                SemanticType.DATE
                if non_null_count >= self._config.semantic_min_non_null
                else SemanticType.UNKNOWN
            )
            sem_conf = 1.0 if sem_type == SemanticType.DATE else 0.0
            top_raw = self._collect_top_k(lf, col)
            top_vals = compute_top_k(
                top_raw,
                k=self._config.top_k,
                long_threshold=self._config.long_string_threshold,
                truncate_to=self._config.long_string_truncate,
            )
            return ColumnProfile(
                name=col,
                data_type=str(dtype),
                semantic_type=sem_type,
                semantic_confidence=sem_conf,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                min=_format_temporal(agg.get(f"{col}::min")),
                max=_format_temporal(agg.get(f"{col}::max")),
                top_values=top_vals,
            )

        # String / Categorical
        return self._build_string_profile(
            lf,
            col,
            dtype=dtype,
            row_count=row_count,
            null_count=null_count,
            distinct_count=distinct_count,
            agg=agg,
        )

    def _build_numeric_profile(
        self,
        lf: pl.LazyFrame,
        col: str,
        *,
        dtype: pl.DataType,
        row_count: int,
        null_count: int,
        distinct_count: int,
        agg: dict[str, Any],
    ) -> ColumnProfile:
        min_val = format_numeric_bound(agg.get(f"{col}::min"))
        max_val = format_numeric_bound(agg.get(f"{col}::max"))
        mean_val = _safe_float(agg.get(f"{col}::mean"))
        median_val = _safe_float(agg.get(f"{col}::median"))
        std_val = _safe_float(agg.get(f"{col}::std"))
        p25_val = _safe_float(agg.get(f"{col}::p25"))
        p75_val = _safe_float(agg.get(f"{col}::p75"))
        p95_val = _safe_float(agg.get(f"{col}::p95"))
        skew_val = _safe_float(agg.get(f"{col}::skew"))

        nans = int(agg.get(f"{col}::nans") or 0)
        infs = int(agg.get(f"{col}::infs") or 0)
        finite_count = row_count - null_count - nans - infs

        sem_type = (
            SemanticType.NUMBER
            if finite_count >= self._config.semantic_min_non_null
            else SemanticType.UNKNOWN
        )
        sem_conf = 1.0 if sem_type == SemanticType.NUMBER else 0.0

        histogram: list[HistogramBin] = []
        if finite_count > 0:
            finite_expr = (
                pl.col(col).filter(pl.col(col).is_finite())
                if _is_dtype(dtype, _FLOAT_DTYPES)
                else pl.col(col).drop_nulls()
            )
            vals = lf.select(finite_expr.cast(pl.Float64).alias("v")).collect()["v"].to_list()
            histogram = compute_histogram(vals, bins=self._config.histogram_bins)

        top_raw = self._collect_top_k(lf, col)
        top_vals = compute_top_k(
            top_raw,
            k=self._config.top_k,
            long_threshold=self._config.long_string_threshold,
            truncate_to=self._config.long_string_truncate,
        )

        return ColumnProfile(
            name=col,
            data_type=str(dtype),
            semantic_type=sem_type,
            semantic_confidence=sem_conf,
            row_count=row_count,
            null_count=null_count,
            distinct_count=distinct_count,
            min=min_val,
            max=max_val,
            mean=mean_val,
            median=median_val,
            std=std_val,
            p25=p25_val,
            p75=p75_val,
            p95=p95_val,
            skewness=skew_val,
            top_values=top_vals,
            histogram=histogram,
        )

    def _build_string_profile(
        self,
        lf: pl.LazyFrame,
        col: str,
        *,
        dtype: pl.DataType,
        row_count: int,
        null_count: int,
        distinct_count: int,
        agg: dict[str, Any],
    ) -> ColumnProfile:
        blank_count = int(agg.get(f"{col}::blanks") or 0)
        placeholder_count = int(agg.get(f"{col}::placeholders") or 0)
        min_len_raw = agg.get(f"{col}::min_len")
        max_len_raw = agg.get(f"{col}::max_len")
        min_len = int(min_len_raw) if min_len_raw is not None else None
        max_len = int(max_len_raw) if max_len_raw is not None else None
        min_str = agg.get(f"{col}::min")
        max_str = agg.get(f"{col}::max")

        sample_vals: list[str | None] = (
            lf.select(
                pl.col(col).cast(pl.String).drop_nulls().head(self._config.semantic_sample_rows)
            )
            .collect()[col]
            .to_list()
        )
        sem_type, sem_conf = detect_semantic_type(
            sample_vals,
            column_name=col,
            physical_dtype=str(dtype),
            default_phone_region=self._config.default_phone_region,
            min_non_null=self._config.semantic_min_non_null,
            confidence_threshold=self._config.semantic_confidence_threshold,
        )
        text_patterns = detect_text_patterns(
            sample_vals,
            placeholders=self._config.placeholders,
            min_non_null=self._config.semantic_min_non_null,
            confidence_threshold=self._config.semantic_confidence_threshold,
        )

        fetch_k = max(self._config.top_k * 5, 50)
        top_raw = self._collect_top_k(lf, col, limit=fetch_k)
        top_vals = compute_top_k(
            top_raw,
            k=fetch_k,
            long_threshold=self._config.long_string_threshold,
            truncate_to=self._config.long_string_truncate,
        )
        top_vals = apply_privacy_to_top_values(
            top_vals,
            sem_type,
            allow_raw_pii=self._config.allow_raw_pii,
            k_anonymity_min=self._config.k_anonymity_min,
        )[: self._config.top_k]

        return ColumnProfile(
            name=col,
            data_type=str(dtype),
            semantic_type=sem_type,
            semantic_confidence=sem_conf,
            row_count=row_count,
            null_count=null_count,
            blank_count=blank_count,
            placeholder_count=placeholder_count,
            distinct_count=distinct_count,
            min=str(min_str) if min_str is not None else None,
            max=str(max_str) if max_str is not None else None,
            min_length=min_len,
            max_length=max_len,
            top_values=top_vals,
            text_looks_numeric=text_patterns.text_looks_numeric,
            text_looks_date=text_patterns.text_looks_date,
        )

    def _collect_top_k(
        self, lf: pl.LazyFrame, col: str, *, limit: int | None = None
    ) -> list[tuple[str | None, int]]:
        k = limit if limit is not None else self._config.top_k
        grouped = (
            lf.select(pl.col(col).cast(pl.String).alias("val"))
            .filter(pl.col("val").is_not_null())
            .group_by("val")
            .len()
            .sort(["len", "val"], descending=[True, False])
            .head(k)
            .collect()
        )
        return [(row["val"], int(row["len"])) for row in grouped.iter_rows(named=True)]


__all__ = ["PolarsProfiler"]
