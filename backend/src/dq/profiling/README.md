# `dq.profiling` — Data Profiling & Semantic Discovery

## Purpose
Computes column-level statistics, histograms, top-k frequent values, semantic types,
disguised-null counts, and text-as-number/date flags for both file datasets (Polars)
and PostgreSQL tables/virtual versions (pushdown SQL via `sqlglot`).

## Public API (`dq.profiling`)
- **Service & API**: `ProfilingService`, `make_cache_key`, `create_profiling_router`,
  `StartProfileRequest`, `StartProfileResponse`
- **Engines**: `PolarsProfiler`, `PgProfiler` (both implement `dq.contracts.ports.ProfileEngine`)
- **Repositories & Models**: `ProfileRepository`, `InMemoryProfileRepository`,
  `SqlAlchemyProfileRepository`, `ProfileRunRecord`, `ProfileRunORM`, `ColumnProfileORM`
- **Domain (pure)**:
  - `ProfilingConfig`, `ProfileDelta`, `ColumnDelta`, `DEFAULT_PLACEHOLDERS`
  - `compute_percentiles`, `compute_skewness`, `compute_histogram`, `compute_top_k`,
    `compute_profile_deltas`
  - `detect_semantic_type`, `SEMANTIC_PRECEDENCE`
  - `detect_text_patterns`, `TextPatternResult`, `count_disguised_nulls`,
    `is_disguised_null`, `has_leading_zero_integers`
  - `mask_email`, `mask_phone`, `mask_id`, `mask_value`, `apply_privacy_to_top_values`
  - `PostgresProfilePlanner`

## Design Decisions
1. **Large integers (> 2^53)**: `ColumnProfile.min` and `ColumnProfile.max` are typed
   `float | str | None`. Integers with `abs(val) > 2**53` are stored as `str` so
   Pydantic JSON serialization never silently rounds them to IEEE-754 float64.
2. **NaN / +/-Inf**: Excluded from `min`, `max`, `mean`, `median`, `std`, percentiles,
   `skewness`, and `histogram` in both Polars and SQL (`PostgresProfilePlanner`).
3. **Privacy & k-anonymity**: For `email`, `phone`, and `id` columns, values occurring
   fewer than `k_anonymity_min` (default 5) times are omitted from `top_values` before
   masking (`a***@d***.com`), unless `ProfilingConfig.allow_raw_pii=True`.
4. **Cancellation**: Cooperative cancellation is checked before start, between column
   chunks, and before persisting. Cancelled runs raise `AppError(JOB_CANCELLED)` and
   commit nothing to the repository.
5. **Partial failures**: In `PgProfiler`, a failing/timed-out column chunk sets
   `ColumnProfile.error` on those columns without failing the overall run.
