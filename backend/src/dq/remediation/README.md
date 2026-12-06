# Remediation and Versions (`dq.remediation`)

## Purpose
Provides deterministic, explainable data remediation (`FixHandler` registry with 14 handlers),
canonical recipe hashing and validation, immutable dataset version tracking with optimistic
concurrency, the `FixPlan` approval workflow (maker-checker + production Data Steward rule),
and atomic chunked Parquet/CSV export.

Every fix handler has both a Polars `apply` implementation (for files and samples) and a
`sqlglot` `to_select` AST builder (for virtual PostgreSQL versions without copying data).

## Public API
- `RemediationService`: orchestrates handler catalogue, recommendations, previews,
  version registration/resolution/restore, `FixPlan` lifecycle (`create_plan`, `submit_plan`,
  `approve_plan`, `reject_plan`, `apply_plan`, `revert_plan`), and `export_dataset_version`.
- `FixHandlerRegistry`, `default_registry()`, `BaseFixHandler`, `HandlerMetadata`:
  registry and metadata for all 14 handlers (`impute_numeric`, `impute_text`,
  `replace_invalid`, `drop_null_rows`, `dedupe`, `trim`, `collapse_spaces`,
  `change_case`, `standardize_categories`, `cast_type`, `strip_symbols`,
  `clip_outliers`, `normalize_dates`, `fill_dates`).
- `build_recipe`, `append_recipes`, `validate_recipe`, `compute_recipe_hash`,
  `recipe_canonical_json`, `MAX_RECIPE_STEPS`: canonical recipe helpers (max 50 steps).
- `compile_recipe_sql`, `step_to_select`, `compile_recipe_polars`, `apply_polars_step`:
  flat SQL and Polars recipe compilers.
- `DatasetVersionRecord`, `RemediationRepository`, `InMemoryRemediationRepo`,
  `SqlRemediationRepo`: version and plan persistence.
- `export_version`, `ExportResult`, `SandboxWriter`, `DisabledSandboxWriter`:
  atomic chunked export and disabled sandbox-schema interface.
- `router`: FastAPI router mounted under `/remediation`.

## Decisions
1. **Recipe hash excludes ephemeral `step_id`**: `compute_recipe_hash` hashes each step's
   `(fix_type, column, params)` via `sha256_canonical`, so identical logical recipes
   produce the exact same hash across runs and dictionary key orderings.
2. **Flat SQL compilation**: `compile_recipe_sql` composes consecutive column transforms
   and `drop_null_rows` filters into a single `SELECT` projection/predicate, introducing
   a subquery boundary only for window-based steps (`dedupe`, `ffill`/`bfill`).
3. **Concurrent proposals on the same head**: Submitting a second `FixPlan` while an
   active `PROPOSED` or `APPROVED` plan already targets the same `base_version_id` raises
   `CONFLICT` immediately, in addition to optimistic concurrency on `append_version`.
4. **Mode tie-breaking and integer median cast**: Mode ties break deterministically by
   smallest value. `impute_numeric` with a fractional median defaults to `cast_policy="float"`
   (casting integer columns to `Float64`/`DOUBLE`), or `"round"` when configured.
5. **Sandbox-schema write**: `DisabledSandboxWriter` is wired by default and raises
   `AppError(FORBIDDEN, "Sandbox schema write is not enabled")`.
