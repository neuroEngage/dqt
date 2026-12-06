# Architecture

## 1. Module map
| Module | Team | Feature | Responsibility |
|---|---|---|---|
| `contracts`, `platform`, `testing` | T0 | all | Frozen types and ports, config, errors, logging, DB base, fakes |
| `identity` | T1 | auth, RBAC | Users, sessions, workspaces, roles, maker-checker, audit log |
| `sources` | T2 | F1, F2 | Connectors, secrets, catalog, file ingest, SQLGuard, row keys |
| `profiling` | T3 | F3 | Column statistics, semantic types, sampling, histograms |
| `quality` | T4 | F4, F5 | Rule AST, compilers, rule catalogue, scoring, issues, affected rows |
| `remediation` | T5 | F6 | Fix handlers, recipes, versions, approval workflow, export |
| `insights` | T6 | F7, F8 | Snapshots, comparison, reports (PDF/HTML/CSV) |
| `jobs` | T7 | all | Job runner, progress, cancellation, concurrency, pipelines |
| `api` | T8 | all | App factory, wiring, middleware, auth dependency, OpenAPI |
| frontend | T9 | minimal | Shell, typed client, Login/Connect/Discover |
| tests, golden data | T10 | all | Golden data, conformance, equivalence, vertical slice, security |

Layering (arrows mean "may import"): `api, jobs -> modules -> contracts, platform`.
Inside a module: `api -> service -> domain`, `adapters -> domain`, nothing imports `api`.

## 2. Core concepts
- **Dataset**: a registered table, query or file. Never copied from the source.
- **Version**: immutable. v1 is the registered state. Each applied fix plan creates the
  next version holding the **cumulative recipe** (parent steps plus the new steps).
- **Recipe**: ordered list of `RecipeStep`s with every computed constant already frozen
  (the median, the mode...). Canonical JSON, hashed with SHA-256. Same recipe on the same
  base gives the same result, always.
- **Virtual version (PostgreSQL)**: base table plus recipe compiled to a SQL `SELECT`
  (`FixHandler.to_select`). Profiling and checks run over it with pushdown. Nothing is
  copied, so a 400 GB table is fine. **File version**: the recipe is applied with Polars
  and written as Parquet.
- **Snapshot**: metrics, histograms and score captured per version. Compare (F7) is a diff
  of two stored snapshots and never touches the source.
- **Row key**: columns identifying a row (primary key, else unique index, else a column
  chosen by the user). Needed by affected-rows paging, dedupe and previews.

## 3. Vertical slice (acceptance test T10.6)
upload golden CSV -> register dataset v1 -> profile -> assess -> list issues -> read
affected rows -> mark one value valid -> propose fix -> same user cannot approve ->
steward approves -> v2 created -> re-assess -> snapshot -> compare v1/v2 -> report PDF+CSV
-> audit chain verifies -> viewer cannot propose.

## 4. Roles and permissions
| Permission | Admin | Source Mgr | Analyst | Data Steward | Viewer |
|---|:-:|:-:|:-:|:-:|:-:|
| connection:manage | Y | Y | | | |
| dataset:register | Y | Y | | | |
| dataset:read | Y | Y | Y | Y | Y |
| profile:run, assess:run | Y | Y | Y | Y | |
| issue:disposition | Y | | Y | Y | |
| query:run | Y | | Y | Y | |
| fix:propose | Y | | Y | Y | |
| fix:approve, fix:revert | Y | | | Y | |
| compare:run | Y | Y | Y | Y | |
| report:read | Y | Y | Y | Y | Y |
| report:generate | Y | Y | Y | Y | |
| report:export_rows | Y | | | Y | |
| member:manage, audit:read | Y | | | | |
Roles are per workspace. `Admin` is global. Maker-checker: the approver of a fix must differ
from its proposer, even for Admin. Fixes on a `production` connection always need a Data
Steward approval and can never be applied directly.

## 5. Rule AST and the null contract
A `Predicate` describes a **valid** row; a violation is a row where it is false.
- `NOT_NULL`, `NOT_BLANK`, `NOT_PLACEHOLDER` fail on NULL (or blank/placeholder).
- Every other leaf op treats NULL as **not applicable (passes)**. Combine with `NOT_NULL`
  to also catch missing values. This avoids SQL three-valued-logic surprises.
- `UNIQUE`: NULLs never collide. `NO_DUPLICATE_ROWS`: NULLs compare as equal.
- `AND`/`OR`/`NOT` operate on that two-valued result. Max depth 5, max 30 nodes.
- Two compilers implement the same semantics: `PolarsEngine` and `PostgresEngine`
  (sqlglot, Postgres dialect). T10 proves they agree with property tests (the SQL side is
  run through DuckDB over the same frame).
- Custom regexes: max 500 chars, restricted to a documented common subset that compiles in
  both Rust-regex and POSIX/ARE; case-insensitivity via an explicit flag.

## 6. Profiling plan (PostgreSQL) and privacy
1. Metadata first: `pg_class.reltuples`, `pg_stats` (null_frac, n_distinct, MCVs).
   `reltuples = -1` means never analysed -> row count unknown, do an exact count.
2. Exact when `row_estimate <= max_exact_rows`, else `TABLESAMPLE SYSTEM (pct) REPEATABLE (seed)`
   sized to `target_sample_rows`. Mark `is_estimated` and `sample_pct` everywhere it shows.
3. One scan per column chunk (<= 40 columns) using conditional aggregation:
   count, nulls, blanks, placeholders, distinct, min/max/avg/stddev, `percentile_cont`.
   Top-k and histogram (`width_bucket`) are separate small queries.
4. Semantic type and text-as-number/date detection run in Polars on a 10k-row sample:
   a type matches when >= 95% of non-null values fit and there are >= 20 non-null values.
5. A failing column chunk yields `ColumnProfile.error`, never a failed run.
6. Privacy: `top_values` for columns with semantic type email/phone/id are masked
   (`a***@d***.com`) unless the workspace allows raw values, and any value occurring
   fewer than 5 times is hidden (k-anonymity).
7. File datasets are read with **all columns as text** first, then typed. This keeps
   leading zeros, big integers and "N/A" in numeric columns visible to the profiler.

## 7. Scoring (explainable)
- Rule pass rate `p = 1 - violations / checked_rows` (rules with `checked_rows = 0` are excluded).
- Weight by severity: critical 4, high 3, medium 2, low 1.
- Dimension score `= 100 * sum(w * p) / sum(w)`. Overall `= mean of dimension scores` that
  have at least one rule (equal dimension weights, configurable).
- Status: `FAILED` if `violations > 0` and `pct >= fail_pct`; `WARNING` if `violations > 0`
  and `pct >= warn_pct`; else `PASSED`. `fail_pct = 0` means any violation fails.
- Labels: >= 90 Healthy, 70-89 Needs attention, < 70 At risk. No evaluable rules -> overall 0,
  label "Not assessed" (the UI shows a dash).
- Issue severity = rule severity, raised one level when the rule FAILED with `pct >= 5`.
- The workbench's own review-safe label (default "Not available") is **not** counted as a
  placeholder or invalid value on later assessments; it is reported as `remediated_values`.

## 8. Fix workflow
States: `DRAFT -> PROPOSED -> APPROVED -> APPLIED`, plus `PROPOSED -> REJECTED` and
`APPLIED -> REVERTED`. Only the proposer can withdraw a draft. Approval is idempotent.
A plan whose `base_version_id` is no longer the head is `CONFLICT` and must be re-proposed.
Revert creates a new head version equal to an earlier recipe; history is never deleted.
Applying a plan emits "version created", and T7's pipeline re-assesses and snapshots it.

## 9. Metadata tables (names only; each module owns its own)
identity: users, sessions, workspaces, memberships, audit_events.
sources: connections, catalog_tables, catalog_columns, catalog_relationships, uploads, datasets, dataset_row_keys.
profiling: profile_runs, column_profiles. quality: rules, assessments, rule_results,
issues, issue_dispositions, accepted_values. remediation: fix_plans, dataset_versions,
fix_approvals. insights: snapshots, saved_metrics, comparisons, reports. jobs: jobs.

## 10. Scale rules
Register datasets; never auto-profile 20,000 tables. Catalog endpoints are server-paged.
Pushdown first, Polars on samples and files. Bounded parallelism per source (default 3).
Failing keys are capped (default 100,000) and stored as Parquet; screens page over them.

## 11. Errors
Every failure is an `AppError(code: ErrorCode, message, details)`. The API returns
`{"code", "message", "details", "request_id"}`. Never leak stack traces or SQL.

## 12. Contract Change Requests
Write `docs/ccr/NNN-title.md`, notify the Manager, stop that part of your work. T0 applies
approved changes, bumps `CONTRACTS_VERSION`, and tags `contracts-vN`.
