# Quality Module (`dq.quality`)

## Purpose
Implements rule AST validation, Polars and PostgreSQL predicate evaluation engines,
built-in rule generation, explainable quality scoring, issue lifecycle management,
and row-level investigation/disposition/export.

## Public API
Exported from `dq.quality`:
- **Service & API**: `QualityService`, `router`
- **Engines & Repositories**: `PolarsEngine`, `PostgresEngine`, `QualityRepository`,
  `InMemoryQualityRepository`, `SqlQualityRepository`
- **Domain**:
  - AST: `validate_predicate`, `validate_regex_pattern`, `predicate_from_dict`, `referenced_columns`
  - Catalogue: `DefaultRuleCatalogue`, `find_fuzzy_duplicates`
  - Scoring: `score_assessment`, `score_label`
  - Issues: `derive_issues`, `escalate_severity`, `rank_issues`
  - SQL Compiler: `compile_valid_expr`, `compile_reason_expr`, `build_evaluation_sql`,
    `build_affected_rows_sql`

## Design Decisions
1. **Two-valued NULL contract**: `NOT_NULL`, `NOT_BLANK`, and `NOT_PLACEHOLDER` fail on NULL.
   All other leaf operators treat NULL as not applicable (`TRUE`), preventing SQL 3VL surprises.
2. **SQL portability (PostgreSQL & DuckDB)**: `domain/sql_compiler.py` builds ASTs with `sqlglot`
   using Postgres dialect (`~` / `~*`, `PERCENTILE_CONT`, `STDDEV_SAMP`) and AST-quoted literals
   so the exact same compiled SQL runs against both PostgreSQL and DuckDB (`FakeSourceConnector`).
3. **Virtual version support**: `PostgresEngine` accepts an optional `recipe_sql_builder`
   callback so `dq.quality` never imports `dq.remediation` directly.
4. **Unstable keys**: When `DatasetRef.row_key` is empty, `PolarsEngine` and `PostgresEngine`
   fall back to 1-based row numbers (`{"__row_number": n}`) and record `"unstable keys"` in
   `engine.last_warnings`.
5. **Remediation-safe label**: `"Not available"` is excluded from placeholder and format/set
   violations on subsequent assessments per `ARCHITECTURE.md` section 7.
6. **Custom rule authorisation**: Custom rule CRUD requires `Permission.ASSESS_RUN` (the
   highest quality-authoring permission in `dq.contracts.enums.Permission`), while row export
   requires `Permission.REPORT_EXPORT_ROWS`.
