"""PostgreSQL ProfileEngine adapter executing PostgresProfilePlanner queries."""

from __future__ import annotations

import math
import time
from typing import Any

from dq.contracts.enums import ErrorCode, SemanticType
from dq.contracts.models import (
    ColumnInfo,
    ColumnProfile,
    DatasetRef,
    HistogramBin,
    SamplingPolicy,
    TableProfile,
)
from dq.contracts.ports import Clock, ProgressReporter, SourceConnector
from dq.platform.clock import SystemClock
from dq.platform.errors import AppError, validation_error
from dq.profiling.domain.disguised_nulls import detect_text_patterns
from dq.profiling.domain.masking import apply_privacy_to_top_values
from dq.profiling.domain.pg_planner import (
    PostgresProfilePlanner,
    chunk_columns,
    is_bool_pg_type,
    is_complex_pg_type,
    is_numeric_pg_type,
    is_temporal_pg_type,
    should_sample,
)
from dq.profiling.domain.semantic import detect_semantic_type
from dq.profiling.domain.stats import (
    ProfilingConfig,
    compute_top_k,
    format_numeric_bound,
    normalize_negative_zero,
)


def _split_relation(relation: str) -> tuple[str, str]:
    if "." in relation:
        schema, table = relation.split(".", 1)
        return schema, table
    return "public", relation


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    fv = float(val)
    if not math.isfinite(fv):
        return None
    return normalize_negative_zero(fv)


class PgProfiler:
    """PostgreSQL ``ProfileEngine`` adapter using ``SourceConnector.run_readonly``."""

    def __init__(
        self,
        connector: SourceConnector,
        *,
        planner: PostgresProfilePlanner | None = None,
        config: ProfilingConfig | None = None,
        clock: Clock | None = None,
        dialect: str = "postgres",
    ) -> None:
        self._connector = connector
        self._planner = planner or PostgresProfilePlanner()
        self._config = config or ProfilingConfig()
        self._clock = clock or SystemClock()
        self._dialect = dialect

    def _resolve_target_columns(
        self, schema: str, table: str, columns: list[str] | None
    ) -> list[ColumnInfo]:
        all_cols = self._connector.columns(schema, table)
        if columns is None:
            return list(all_cols)
        col_map = {c.name: c for c in all_cols}
        missing = [c for c in columns if c not in col_map]
        if missing:
            raise validation_error(
                f"Unknown columns requested for profiling: {', '.join(missing)}",
                {"missing_columns": missing},
            )
        return [col_map[c] for c in columns]

    def _resolve_sampling(
        self, schema: str, table: str, sampling: SamplingPolicy
    ) -> tuple[int, bool, float | None]:
        row_estimate = self._get_row_estimate(schema, table)
        if row_estimate is None:
            cnt_sql = self._planner.build_row_count_query(schema, table, dialect=self._dialect)
            cnt_df = self._connector.run_readonly(
                cnt_sql, limit=1, timeout_s=self._config.query_timeout_s, trusted=True
            )
            row_estimate = int(cnt_df["row_count"][0]) if cnt_df.height > 0 else 0
        is_estimated, sample_pct = should_sample(row_estimate, sampling)
        return row_estimate, is_estimated, sample_pct

    def profile(
        self,
        ref: DatasetRef,
        *,
        columns: list[str] | None,
        sampling: SamplingPolicy,
        progress: ProgressReporter,
    ) -> TableProfile:
        """Profile a PostgreSQL relation following ARCHITECTURE section 6."""
        started = time.perf_counter()
        if progress.cancelled():
            raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled before start")

        schema, table = _split_relation(ref.relation)
        target_cols = self._resolve_target_columns(schema, table, columns)
        row_estimate, is_estimated, sample_pct = self._resolve_sampling(schema, table, sampling)

        if row_estimate == 0 or not target_cols:
            empty_profiles = [
                ColumnProfile(name=c.name, data_type=c.data_type, row_count=0) for c in target_cols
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

        col_profiles: list[ColumnProfile] = []
        total_cols = len(target_cols)
        processed = 0
        reported_row_count = row_estimate

        for chunk in chunk_columns(target_cols, self._config.chunk_size):
            if progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled")

            agg_sql = self._planner.build_chunk_agg_query(
                schema,
                table,
                chunk,
                sample_pct=sample_pct,
                seed=sampling.seed,
                placeholders=self._config.placeholders,
                dialect=self._dialect,
            )
            try:
                agg_df = self._connector.run_readonly(
                    agg_sql,
                    limit=1,
                    timeout_s=self._config.query_timeout_s,
                    trusted=True,
                )
                agg_row = agg_df.to_dicts()[0] if agg_df.height > 0 else {}
            except Exception as exc:
                err_msg = str(exc)
                for col_info in chunk:
                    col_profiles.append(
                        ColumnProfile(
                            name=col_info.name,
                            data_type=col_info.data_type,
                            row_count=reported_row_count,
                            error=err_msg,
                        )
                    )
                    processed += 1
                    progress.report(
                        100.0 * processed / total_cols,
                        f"{processed} of {total_cols} columns",
                    )
                continue

            if not is_estimated and "__row_count" in agg_row:
                reported_row_count = int(agg_row["__row_count"])

            for idx, col_info in enumerate(chunk):
                if progress.cancelled():
                    raise AppError(ErrorCode.JOB_CANCELLED, "Profiling cancelled")
                cp = self._build_column_profile(
                    schema,
                    table,
                    col_info,
                    idx=idx,
                    agg=agg_row,
                    table_row_count=reported_row_count,
                    is_estimated=is_estimated,
                    sample_pct=sample_pct,
                    seed=sampling.seed,
                )
                col_profiles.append(cp)
                processed += 1
                progress.report(
                    100.0 * processed / total_cols,
                    f"{processed} of {total_cols} columns",
                )

        return TableProfile(
            dataset_id=ref.dataset_id,
            version_id=ref.version_id,
            row_count=reported_row_count,
            is_estimated=is_estimated,
            sample_pct=sample_pct,
            columns=col_profiles,
            duration_s=time.perf_counter() - started,
            created_at=self._clock.now(),
        )

    def _get_row_estimate(self, schema: str, table: str) -> int | None:
        if self._dialect != "postgres":
            return None
        try:
            meta_sql = self._planner.build_metadata_query(schema, table)
            df = self._connector.run_readonly(
                meta_sql, limit=1, timeout_s=self._config.query_timeout_s, trusted=True
            )
            if df.height == 0:
                return None
            val = int(df["reltuples"][0])
            return None if val < 0 else val
        except Exception:
            return None

    def _build_column_profile(
        self,
        schema: str,
        table: str,
        col_info: ColumnInfo,
        *,
        idx: int,
        agg: dict[str, Any],
        table_row_count: int,
        is_estimated: bool,
        sample_pct: float | None,
        seed: int,
    ) -> ColumnProfile:
        prefix = f"__c{idx}_"
        row_count = int(agg.get("__row_count") or table_row_count)
        null_count = int(agg.get(f"{prefix}nulls") or 0)

        if is_complex_pg_type(col_info.data_type):
            return ColumnProfile(
                name=col_info.name,
                data_type=col_info.data_type,
                semantic_type=SemanticType.UNKNOWN,
                semantic_confidence=0.0,
                row_count=row_count,
                null_count=null_count,
            )

        distinct_count = int(agg.get(f"{prefix}distinct") or 0)

        if is_bool_pg_type(col_info.data_type):
            top_vals = self._fetch_top_k(
                schema, table, col_info.name, sample_pct=sample_pct, seed=seed
            )
            return ColumnProfile(
                name=col_info.name,
                data_type=col_info.data_type,
                semantic_type=SemanticType.UNKNOWN,
                semantic_confidence=0.0,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                distinct_is_estimated=is_estimated,
                top_values=top_vals,
            )

        if is_numeric_pg_type(col_info.data_type):
            min_raw = agg.get(f"{prefix}min")
            max_raw = agg.get(f"{prefix}max")
            min_val = format_numeric_bound(min_raw)
            max_val = format_numeric_bound(max_raw)
            mean_val = _opt_float(agg.get(f"{prefix}mean"))
            std_val = _opt_float(agg.get(f"{prefix}std"))
            p25_val = _opt_float(agg.get(f"{prefix}p25"))
            median_val = _opt_float(agg.get(f"{prefix}median"))
            p75_val = _opt_float(agg.get(f"{prefix}p75"))
            p95_val = _opt_float(agg.get(f"{prefix}p95"))

            non_null = row_count - null_count
            sem_type = (
                SemanticType.NUMBER
                if non_null >= self._config.semantic_min_non_null
                else SemanticType.UNKNOWN
            )
            sem_conf = 1.0 if sem_type == SemanticType.NUMBER else 0.0

            histogram = self._fetch_histogram(
                schema,
                table,
                col_info.name,
                min_raw=min_raw,
                max_raw=max_raw,
                non_null=non_null,
                sample_pct=sample_pct,
                seed=seed,
            )
            top_vals = self._fetch_top_k(
                schema, table, col_info.name, sample_pct=sample_pct, seed=seed
            )
            return ColumnProfile(
                name=col_info.name,
                data_type=col_info.data_type,
                semantic_type=sem_type,
                semantic_confidence=sem_conf,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                distinct_is_estimated=is_estimated,
                min=min_val,
                max=max_val,
                mean=mean_val,
                median=median_val,
                std=std_val,
                p25=p25_val,
                p75=p75_val,
                p95=p95_val,
                top_values=top_vals,
                histogram=histogram,
            )

        if is_temporal_pg_type(col_info.data_type):
            non_null = row_count - null_count
            sem_type = (
                SemanticType.DATE
                if non_null >= self._config.semantic_min_non_null
                else SemanticType.UNKNOWN
            )
            sem_conf = 1.0 if sem_type == SemanticType.DATE else 0.0
            min_raw = agg.get(f"{prefix}min")
            max_raw = agg.get(f"{prefix}max")
            top_vals = self._fetch_top_k(
                schema, table, col_info.name, sample_pct=sample_pct, seed=seed
            )
            return ColumnProfile(
                name=col_info.name,
                data_type=col_info.data_type,
                semantic_type=sem_type,
                semantic_confidence=sem_conf,
                row_count=row_count,
                null_count=null_count,
                distinct_count=distinct_count,
                distinct_is_estimated=is_estimated,
                min=str(min_raw) if min_raw is not None else None,
                max=str(max_raw) if max_raw is not None else None,
                top_values=top_vals,
            )

        # String column
        blank_count = int(agg.get(f"{prefix}blanks") or 0)
        placeholder_count = int(agg.get(f"{prefix}placeholders") or 0)
        min_len_raw = agg.get(f"{prefix}min_len")
        max_len_raw = agg.get(f"{prefix}max_len")
        min_str = agg.get(f"{prefix}min")
        max_str = agg.get(f"{prefix}max")

        sample_vals = self._fetch_text_sample(
            schema, table, col_info.name, sample_pct=sample_pct, seed=seed
        )
        sem_type, sem_conf = detect_semantic_type(
            sample_vals,
            column_name=col_info.name,
            physical_dtype=col_info.data_type,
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
        top_vals = self._fetch_top_k(
            schema, table, col_info.name, limit=fetch_k, sample_pct=sample_pct, seed=seed
        )
        top_vals = apply_privacy_to_top_values(
            top_vals,
            sem_type,
            allow_raw_pii=self._config.allow_raw_pii,
            k_anonymity_min=self._config.k_anonymity_min,
        )[: self._config.top_k]

        return ColumnProfile(
            name=col_info.name,
            data_type=col_info.data_type,
            semantic_type=sem_type,
            semantic_confidence=sem_conf,
            row_count=row_count,
            null_count=null_count,
            blank_count=blank_count,
            placeholder_count=placeholder_count,
            distinct_count=distinct_count,
            distinct_is_estimated=is_estimated,
            min=str(min_str) if min_str is not None else None,
            max=str(max_str) if max_str is not None else None,
            min_length=int(min_len_raw) if min_len_raw is not None else None,
            max_length=int(max_len_raw) if max_len_raw is not None else None,
            top_values=top_vals,
            text_looks_numeric=text_patterns.text_looks_numeric,
            text_looks_date=text_patterns.text_looks_date,
        )

    def _fetch_top_k(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        limit: int | None = None,
        sample_pct: float | None = None,
        seed: int = 42,
    ) -> list[Any]:
        k = limit if limit is not None else self._config.top_k
        sql = self._planner.build_top_k_query(
            schema, table, column, limit=k, sample_pct=sample_pct, seed=seed, dialect=self._dialect
        )
        df = self._connector.run_readonly(
            sql, limit=k, timeout_s=self._config.query_timeout_s, trusted=True
        )
        pairs = [(row["val"], int(row["cnt"])) for row in df.iter_rows(named=True)]
        return compute_top_k(
            pairs,
            k=k,
            long_threshold=self._config.long_string_threshold,
            truncate_to=self._config.long_string_truncate,
        )

    def _fetch_histogram(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        min_raw: Any,
        max_raw: Any,
        non_null: int,
        sample_pct: float | None = None,
        seed: int = 42,
    ) -> list[HistogramBin]:
        if min_raw is None or max_raw is None or non_null <= 0:
            return []
        lo = float(min_raw)
        hi = float(max_raw)
        if not (math.isfinite(lo) and math.isfinite(hi)):
            return []
        if lo == hi:
            return [HistogramBin(lower=lo, upper=hi, count=non_null)]

        bins = self._config.histogram_bins
        sql = self._planner.build_histogram_query(
            schema,
            table,
            column,
            min_val=lo,
            max_val=hi,
            bins=bins,
            sample_pct=sample_pct,
            seed=seed,
            dialect=self._dialect,
        )
        df = self._connector.run_readonly(
            sql, limit=bins + 2, timeout_s=self._config.query_timeout_s, trusted=True
        )
        counts = {int(row["bucket"]): int(row["cnt"]) for row in df.iter_rows(named=True)}
        width = (hi - lo) / bins
        return [
            HistogramBin(
                lower=lo + i * width,
                upper=hi if i == bins - 1 else lo + (i + 1) * width,
                count=counts.get(i + 1, 0),
            )
            for i in range(bins)
        ]

    def _fetch_text_sample(
        self,
        schema: str,
        table: str,
        column: str,
        *,
        sample_pct: float | None = None,
        seed: int = 42,
    ) -> list[str | None]:
        limit = self._config.semantic_sample_rows
        sql = self._planner.build_sample_text_query(
            schema,
            table,
            column,
            limit=limit,
            sample_pct=sample_pct,
            seed=seed,
            dialect=self._dialect,
        )
        df = self._connector.run_readonly(
            sql, limit=limit, timeout_s=self._config.query_timeout_s, trusted=True
        )
        return list(df["val"].to_list()) if df.height > 0 else []


__all__ = ["PgProfiler"]
