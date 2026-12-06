# Teams

Waves: **W0** T0, T10a (sequential) -> **W1** T1-T7 (parallel, against contracts and fakes)
-> **W2** T8, T9, T10b (integration) -> **W3** hardening.
Each team has its own worktree: `git worktree add ../wt-<id> -b team/<id>-<name>`.
Every edge case below needs at least one test. Every task is finished when `make check M=<module>` is green.

---
## T0 Foundation  (W0) — owns `src/dq/contracts`, `src/dq/platform`, `src/dq/testing`, `pyproject.toml`, `Makefile`
Mission: make parallel work possible. Contracts already exist; verify and complete the platform.
Tasks
- T0.1 Verify `contracts/` imports, round-trips JSON, and passes `make arch`. Add `tests/contracts/`.
- T0.2 `platform/config.py`: pydantic-settings from env only, `SecretStr`, fail fast with a list of all missing/invalid settings.
- T0.3 `platform/errors.py`: `AppError(code, message, details)`, ErrorCode -> HTTP status map, helper constructors.
- T0.4 `platform/logging.py`: structlog JSON, request/job id context, **redaction filter** (passwords, tokens, keys, emails, long digit strings).
- T0.5 `platform/clock.py` (SystemClock, FixedClock), `platform/ids.py` (time-ordered ids), `platform/hashing.py` (canonical JSON + SHA-256).
- T0.6 `platform/db.py`: SQLAlchemy engine/session factory, naming conventions, base ORM with created/updated columns, Alembic env (metadata DB only; no deployment).
- T0.7 `testing/fakes.py`: in-memory fakes for every port (Clock, SecretVault, Authorizer, AuditLog, JobRunner, ProgressReporter, SourceConnector, DatasetReader), all passing the same conformance tests T10 writes.
- T0.8 Tag `contracts-v1` when done.
Edge cases: missing env vars; empty `DQ_SECRET_KEYS`; secrets absent from `repr`/logs/tracebacks; canonical JSON stable across key order and float formatting (`1.0` vs `1`); ids sortable; FixedClock never drifts; redaction does not corrupt non-sensitive text.
Kickoff: *"You are Team T0 (Foundation). Read AGENTS.md, docs/ARCHITECTURE.md, docs/TEAMS.md section T0 and src/dq/contracts. Work in worktree wt-t0, branch team/t0-foundation, only in the paths T0 owns. Complete T0.1-T0.8 in order, run `make check` after each, and report when done."*

---
## T10a QA foundation  (W0) — owns `tests/golden`, `tests/conftest.py`, `tests/contract`
Tasks
- T10.1 `tests/golden/generate.py`: deterministic (seeded) generator for messy `customers`, `orders`, `payments` data (default 5,000 rows, `--rows` to scale) with **injected defects** and an `expected.json` manifest giving exact counts per defect. Defects: invalid emails (missing @, bad domain, spaces), disguised nulls (`N/A`, `na`, `none`, `-`, `?`, blank, spaces), mixed-case categories (`Mumbai/mumbai/MUMBAI `), exact and near duplicate rows, duplicate ids, negative totals, outliers, numbers as text (with commas, currency symbols, parentheses negatives, leading zeros), dates as text in 3 formats, future dates, NaN/Inf, unicode names, very long strings, constant column, all-null column, orphan foreign keys, trailing/leading whitespace.
- T10.2 Fixtures and markers (`unit`, `pg`, `slow`); a `golden_frame` fixture and a DuckDB helper that runs SQL over a Polars frame.
- T10.3 Port **conformance suites** `tests/contract/test_<port>.py`, parametrised over every implementation (fake and real) of Authorizer, AuditLog, SourceConnector, DatasetReader, JobRunner, PredicateEngine, FixHandler.
Edge cases: generator is byte-identical for the same seed; manifest counts verified by an independent recount; golden files never contain real-looking personal data (synthetic only).
Kickoff: *"You are Team T10a (QA foundation). Read AGENTS.md, docs/TEAMS.md T10. Worktree wt-t10, branch team/t10-qa. Deliver T10.1-T10.3 so every other team can test against the same ground truth."*

---
## T1 Identity, RBAC, Audit  (W1) — owns `src/dq/identity`
Uses: `Clock`, `SecretVault`. Provides: `Authorizer`, `AuditLog`, `IdentityProvider`.
Tasks
- T1.1 `domain/permissions.py`: the role->permission matrix from ARCHITECTURE section 4 as data; pure `has_permission(roles, permission)`.
- T1.2 Users, workspaces, memberships (service + repo). Admin is global; other roles per workspace. A user may be in several workspaces.
- T1.3 `LocalIdentityProvider`: argon2id hashing, password policy (length >= 12, not in a small common-password list), opaque session tokens (256-bit random, only the SHA-256 stored), expiry, rotation on login, logout, revoke-all. Define the `IdentityProvider` interface and an `OidcIdentityProvider` stub that raises a clear "not configured" error (no implementation yet).
- T1.4 `Authorizer`: `require()` (environment-aware) and `require_distinct_actor()`.
- T1.5 `AuditLog`: append-only, hash chain (`hash = sha256(prev_hash + canonical event)`), `verify_chain()` detects tampering, no update/delete API.
- T1.6 `api.py`: login, logout, me, workspace switch, members CRUD, audit list/verify. Cookie sessions (`HttpOnly`, `Secure`, `SameSite=Lax`) plus double-submit CSRF token for unsafe methods.
Edge cases (tests required): wrong password and unknown user give the same message and similar timing; login throttling and temporary lockout; expired, revoked and rotated sessions rejected; session token never stored in plaintext; a role in workspace A grants nothing in B; removing or demoting the **last admin** is refused; disabled user's sessions die immediately; user holding both Analyst and Steward still cannot approve their own fix; concurrent audit writes keep one linear chain; tampering with any stored event makes `verify_chain()` false; permissions exhaustive test (every role x every permission); audit detail never contains secrets; email case-insensitive and unique; CSRF missing/wrong -> 403; resources in other workspaces return 404.
Kickoff: *"You are Team T1 (Identity). Read AGENTS.md, ARCHITECTURE sections 4 and 11, TEAMS T1, contracts. Worktree wt-t1, branch team/t1-identity. Implement T1.1-T1.6 against fakes; make check M=identity must pass."*

---
## T2 Sources and Catalog  (W1) — owns `src/dq/sources`
Uses: `Clock`, `SecretVault`, `Authorizer`, `AuditLog`. Provides: `SourceConnector`, `DatasetReader`, SQLGuard, `SecretVault` implementation.
Tasks
- T2.1 `SecretVault` with `MultiFernet` (key rotation); stored secrets are never returned by any API.
- T2.2 `PostgresConnector`: SQLAlchemy `URL.create` (never string-built URLs), `sslmode` mapped from the "Require SSL / verify certificate" toggle (default `verify-full`), per-session `default_transaction_read_only=on`, `statement_timeout`, `idle_in_transaction_session_timeout`, `application_name`; bounded pool cached per connection id. `test()` returns version, latency, SSL in use, and **whether the user holds write privileges** (warn, or block when policy says so).
- T2.3 Error mapping to `ErrorCode`: wrong password, unknown host, refused, timeout, SSL verification failure, unknown database, insufficient privilege.
- T2.4 Host policy: block loopback, link-local (`169.254.0.0/16`, cloud metadata addresses) and private ranges unless on the admin allow-list; resolve DNS once and connect to that address (DNS rebinding).
- T2.5 Catalog: reflect schemas, tables, columns, PK/FK/unique via `pg_catalog` (fast on 20,000 tables), cached in the metadata DB, with refresh, server-side paging, search, schema filter, sort by rows/size/name. Row and size estimates from `reltuples`/`pg_total_relation_size`.
- T2.6 Relationship graph: declared FKs plus optional **inferred** relationships (name and type match, marked `inferred=True`).
- T2.7 `SQLGuard` (sqlglot, Postgres dialect): exactly one `SELECT`; reject DML/DDL, `SELECT INTO`, data-modifying CTEs, `FOR UPDATE`, `COPY`, dangerous functions (`pg_sleep`, `pg_read_file`, `lo_*`, `dblink*`, `set_config`, `pg_terminate_backend`...), query length cap, comment tricks, multiple statements; clamp/insert `LIMIT`.
- T2.8 File ingest: validate extension **and** magic bytes, size limits (`DQ_MAX_UPLOAD_MB`, lower for Excel), stream to a temp file, detect encoding (charset-normalizer), sniff delimiter, parse everything as text, convert to Parquet atomically (temp then rename), register dataset v1. Support CSV/TSV, Excel (sheet choice), JSON/NDJSON, Parquet.
- T2.9 `DatasetReader`: files via `scan_parquet`; PostgreSQL `sample()` via `TABLESAMPLE ... REPEATABLE`, applying the recipe through the compiled SQL.
- T2.10 Row-key resolution: primary key, else unique non-null index, else user-chosen; validate uniqueness on a sample and warn.
- T2.11 `api.py`: connections CRUD + test, catalog, relationships, uploads, dataset register, row-key set, query preview (`query:run`).
Edge cases (tests required): password with `@ : / ? # %` and unicode; IPv6 host; hostname with trailing dot; SSL cert mismatch vs expired vs untrusted CA (distinct messages); database exists but user lacks CONNECT; statement timeout mid-query is a clean `QUERY_TIMEOUT`; pool exhaustion queues, does not crash; tables: mixed-case, spaces, reserved words, unicode names; partitioned tables (parent shown, children hidden, estimate summed); views, materialized views, foreign tables (flagged by kind); never-analysed tables (`reltuples = -1` -> unknown); schemas the user cannot read (skipped with a warning); 1,000+ column tables; enum/array/jsonb/geometry/domain types (kept, flagged as non-profilable); composite and self-referencing FKs and FKs into other schemas; tables with no key. SQLGuard: `SELECT 1; DROP TABLE x`, `/* */` and `--` hiding a second statement, semicolons inside string literals (allowed), `WITH d AS (DELETE ... RETURNING *) SELECT`, `SELECT ... INTO`, uppercase/quoted function names, `LIMIT` larger than the cap, empty query, non-UTF8. Files: extension/magic mismatch; zip-bomb style xlsx (cap uncompressed size and ratio); UTF-8 BOM, UTF-16, Latin-1, cp1252; `;` `\t` `|` delimiters; quoted newlines; ragged rows; duplicate/empty/whitespace-only headers (rename `col`, `col_2`); header not on row 1 (`header_row` option); hidden/multiple sheets, merged cells, formulas (use cached values), date serials; empty file; header-only file; one-column file; size limit enforced while streaming (not only by header); filename with path traversal or unicode; identical re-upload (content hash -> reuse or new version, user's choice); leading zeros and 19-digit integers preserved; partial files cleaned up on failure; disk full -> clean error.
Kickoff: *"You are Team T2 (Sources). Read AGENTS.md, ARCHITECTURE sections 2, 6, 10, TEAMS T2, contracts. Worktree wt-t2, branch team/t2-sources. Implement T2.1-T2.11. Unit tests use fakes and files only; PostgreSQL tests are @pg."*

---
## T3 Profiling  (W1) — owns `src/dq/profiling`
Uses: `SourceConnector`, `DatasetReader`, `ProgressReporter`, `Clock`. Provides: `ProfileEngine`.
Tasks
- T3.1 `domain/`: statistics types and pure helpers (percentiles, skewness, histogram binning, top-k, masking).
- T3.2 `PolarsProfiler` (lazy, single `select` of all aggregations; all-text read then typed).
- T3.3 Semantic detector: email, phone (`phonenumbers`, configurable default region), date, id, uuid, currency, url, postal code, country code, number; returns type plus confidence (coverage). Rules from ARCHITECTURE section 6.
- T3.4 Disguised-null detector (configurable placeholder list per workspace) and text-as-number / text-as-date detection (leading-zero values are **not** suggested for integer cast).
- T3.5 `PostgresProfilePlanner` (pure SQL builder, sqlglot) plus executor adapter implementing the plan in ARCHITECTURE section 6 (metadata first, exact vs `TABLESAMPLE`, column chunks, separate top-k/histogram queries).
- T3.6 Service: progress per column ("8 of 14 columns"), cooperative cancellation, partial results, cache key `version_id + config hash`, "vs last run" deltas, stale-source detection (row estimate drifted by more than 10%).
- T3.7 `api.py`: start run (returns job id), get run, latest run, column detail.
Edge cases (tests required): empty table (no division by zero); all-NULL column; constant column; all-distinct column; one-row table; boolean columns; NaN and +/-Inf (counted separately, excluded from mean/percentiles); `-0.0`; integers beyond 2^53 (no silent float rounding); mixed-type text; strings > 10,000 chars (top values truncated to 100); emoji/RTL/combining characters; whitespace-only values; sentinel dates `0001-01-01`, `1970-01-01`, `9999-12-31`; tz-aware vs naive timestamps; < 20 non-null values (low-confidence semantic type); two semantic types tie (precedence: uuid > email > url > phone > date > postal > id); min == max histogram (one bin); skewed data; `json`/`array`/`geometry` columns (null count only); 1,000-column table (chunked); one column chunk times out (run still succeeds with `error` on those columns); cancellation mid-run commits nothing; masking applied to email/phone/id top values and k < 5 hidden; Polars and SQL aggregates agree on golden data within tolerance (via DuckDB); sampled runs are reproducible for the same seed and flagged `is_estimated`.
Kickoff: *"You are Team T3 (Profiling). Read AGENTS.md, ARCHITECTURE section 6, TEAMS T3, contracts and tests/golden. Worktree wt-t3, branch team/t3-profiling. Implement T3.1-T3.7."*

---
## T4 Quality: assess and investigate  (W1) — owns `src/dq/quality`
Uses: `ProfileEngine` output (`TableProfile`), `SourceConnector`, `DatasetReader`, `Authorizer`, `AuditLog`. Provides: `RuleCatalogue`, `PredicateEngine`.
Tasks
- T4.1 `domain/ast.py`: validation of `Predicate` (max depth 5, max 30 nodes, columns exist, arg schemas per op, regex length and subset check).
- T4.2 `PolarsEngine` implementing every `PredicateOp` with the null contract (ARCHITECTURE section 5), counting violations and returning a capped sample of failing keys; also a `reason_expr` that labels *why* a row failed (e.g. "Missing @", "Invalid char", "Incomplete domain").
- T4.3 `PostgresEngine`: same semantics compiled with sqlglot to Postgres SQL (violation count, key sample, paged affected rows by keyset on the row key); runs via `run_readonly(trusted=True)`; honours virtual versions by selecting from the recipe SQL.
- T4.4 Built-in rule catalogue (`rules_for(profile, relationships)`): completeness (nulls, blanks, disguised nulls, empty column), validity (email, phone E.164, URL, date range, approved lists), uniqueness (PK, ids, exact duplicate rows; fuzzy duplicates with rapidfuzz on files/samples only, flagged "review"), consistency (case/whitespace variants, mixed date formats, mixed units), accuracy (non-negative amounts, user ranges, IQR/Z-score outliers), timeliness (stale records, future dates), referential integrity from relationships. Rule codes are stable (`EMAIL_FORMAT_02`).
- T4.5 Custom rule builder service: structured JSON -> `Predicate`, validated, saved per workspace, versioned, enable/disable.
- T4.6 Evaluator service: runs enabled rules with bounded parallelism, thresholds -> `CheckStatus`, progress and cancellation, one failing rule never fails the run (`RuleResult.error`).
- T4.7 Scorer (ARCHITECTURE section 7) with per-rule contribution breakdown.
- T4.8 Issues: derive from results with stable identity `(dataset, rule_id, column)`; status carries over between runs; auto-RESOLVED when violations hit 0; severity escalation; ranking.
- T4.9 Investigate: affected rows paged, search, flag-reason filter, "mark as valid" (stores accepted values keyed by rule/column/value hash and excludes them from later runs), export rows (streamed, capped, needs `report:export_rows`).
- T4.10 `api.py`: assessments, rules CRUD, issues, affected rows, dispositions, export.
Edge cases (tests required): NULL contract for every op; empty table -> `checked_rows=0`, PASSED, excluded from score; rule references a dropped/renamed column -> result `error`, not a crash; regex on a numeric column (cast to text); catastrophic-backtracking-style regex rejected or time-limited; emails with `+`, IDN, quoted locals, very long local part (accepted per pragmatic regex), spaces, double `@`; phones without country code (default region), extensions, letters; whitespace-only and zero-width characters; case-insensitive uniqueness variant; NULLs in unique keys; composite and null FKs (null child skipped); cross-source FK skipped with reason; IQR = 0 or std = 0 (no outliers), n < 20 (skipped); `pct == warn_pct` and `== fail_pct` boundaries; float rounding; `WITHIN_AGE` uses the injected Clock; no row key -> sample uses row numbers and sets an "unstable keys" warning; > 100,000 violations (keyset paging, capped export); accepted values survive re-runs and are removed from counts; remediation label "Not available" not counted as placeholder; custom rule bombs (depth/size) rejected; HTML/script in column names and values is returned as plain data; Polars and Postgres(DuckDB-run) engines agree on property tests.
Kickoff: *"You are Team T4 (Quality). Read AGENTS.md, ARCHITECTURE sections 5 and 7, TEAMS T4, contracts, tests/golden. Worktree wt-t4, branch team/t4-quality. Implement T4.1-T4.10 starting with the AST and the Polars engine."*

---
## T5 Remediation and versions  (W1) — owns `src/dq/remediation`
Uses: `DatasetReader`, `Authorizer`, `AuditLog`, `Clock`, profiles. Provides: `FixHandler` registry, version service.
Tasks
- T5.1 Recipe model: canonical JSON, SHA-256 `recipe_hash`, validation that steps compile in order (a column must exist at the point it is used), max 50 steps.
- T5.2 `FixHandler` registry and base class (`applicable`, `recommend`, `resolve`, `apply`, `to_select`, `preview`).
- T5.3 Handlers (each with Polars `apply` **and** SQL `to_select`): `impute_numeric` (mean/median/mode/zero/constant; recommends median when |skew| > 1, else mean), `impute_text` (mode / "Not available" / custom), `replace_invalid` (rule violations -> label or NULL), `drop_null_rows`, `dedupe` (keep first/last, subset columns), `trim`, `collapse_spaces`, `change_case`, `standardize_categories` (mapping, suggestions from case/space/fuzzy clusters), `cast_type`, `strip_symbols` (currency, thousands separators), `clip_outliers`, `normalize_dates`, `fill_dates` (default/ffill/bfill).
- T5.4 Preview: deterministic first-N affected rows (`ORDER BY row_key`), counts: affected, unresolved nulls, next version label.
- T5.5 Version service: create versions with cumulative recipe, `resolve_ref(version)` returning a `DatasetRef`, restore/revert (new head), head tracking with optimistic concurrency.
- T5.6 FixPlan state machine (ARCHITECTURE section 8), maker-checker through `Authorizer`, production rule, audit events for every transition, event emitted on apply.
- T5.7 Export/materialize: Parquet/CSV from a version, streamed in chunks, size cap, atomic; sandbox-schema write is an interface only and **off** (raises "not enabled").
- T5.8 `api.py`: handlers catalogue and recommendations, preview, create/submit/approve/reject/apply/revert, version list.
Edge cases (tests required): imputing an all-NULL column (refuse with a clear error); median of integers (cast policy); mode ties (deterministic: smallest value); imputing a key column (forbidden); mean on text (refused); numeric-as-text must be cast first; dedupe "keep first" with no row key (refuse for databases; file order only for files); dedupe subset with NULLs; case-insensitive dedupe; dropping rows affecting more than 5% needs explicit confirmation and warns when the table is referenced by foreign keys; `cast_type` failure policy (null / fail / keep) and locale numbers (`1,234.56`, `1.234,56`, `(123)`, `12%`, scientific notation, leading zeros warning); ambiguous `dd/mm` vs `mm/dd` dates (refuse unless explicit or one format dominates); two-digit years; timezone normalisation; recipe hash identical across key order and runs; same recipe on same base gives byte-identical Parquet; frozen constants do not change if data changes later; SQL and Polars outputs equal on golden data (DuckDB); concurrent proposals on one head -> second gets `CONFLICT`; approve twice is idempotent; approve a stale base is rejected; reject requires a reason; self-approval blocked for every role; state machine illegal transitions (exhaustive table test); revert twice; applied versions immutable; preview never leaks masked values; very long recipe chain compiles flat (no nested-subquery blow-up).
Kickoff: *"You are Team T5 (Remediation). Read AGENTS.md, ARCHITECTURE sections 2 and 8, TEAMS T5, contracts. Worktree wt-t5, branch team/t5-remediation. Implement T5.1-T5.8; handlers must work for both Polars and SQL."*

---
## T6 Insights: compare and reports  (W1) — owns `src/dq/insights`
Uses: `SourceConnector.run_readonly`, `Authorizer`, `AuditLog`, `Clock`. No import from other feature modules.
Tasks
- T6.1 Snapshot service: capture `VersionSnapshot` (profile summary metrics, dimension scores, rule results summary, histograms, saved-metric values) once per version; immutable.
- T6.2 Saved metrics: name, SQL (via SQLGuard), must return exactly one row with one numeric value; run against the version's relation.
- T6.3 Comparison engine (pure): deltas with units (`pp`, `rows`), direction semantics (lower is better for nulls/invalid, higher is better for scores/completeness), aligned histogram overlays.
- T6.4 Report model builder (pure): deterministic executive-summary text from numbers (no LLM), sections, issue register, fixes with before/after, audit trail, content hash.
- T6.5 Renderers: HTML (Jinja2 autoescape, no remote assets), PDF (WeasyPrint with remote fetching disabled), CSV (issue register; row-level remediation log).
- T6.6 Permission checks (`report:export_rows`) and audit events for generate/export.
- T6.7 `api.py`: snapshots, saved metrics CRUD, comparisons, report generate/download.
Edge cases (tests required): baseline == current (all deltas zero, "no change"); versions of different datasets rejected; metric present in only one snapshot (`None`, not 0); percent change with zero baseline; rounding consistent between UI and report; saved metric returning 0 or many rows/columns, non-numeric, NULL, timeout -> clean error; snapshot immutability; report with zero issues, all resolved, 10,000 issues (PDF shows top 50, CSV has all); column names or values containing `<script>`, `&`, emoji, RTL text (escaped, fonts fall back cleanly); CSV formula injection (cells starting `= + - @` prefixed); masked values stay masked in reports; same inputs and Clock give a byte-identical HTML and equal content hash; dates ISO and UTC; missing profile/assessment for a version -> clear error naming what to run first.
Kickoff: *"You are Team T6 (Insights). Read AGENTS.md, TEAMS T6, contracts. Worktree wt-t6, branch team/t6-insights. Implement T6.1-T6.7."*

---
## T7 Jobs and orchestration  (W1) — owns `src/dq/jobs`
Provides: `JobRunner`, `ProgressReporter`. May import feature modules' public APIs (composition layer).
Tasks
- T7.1 `InlineJobRunner` (synchronous or thread; default for development and tests) and `CeleryJobRunner` (adapter, broker URL from env, tested only in `task_always_eager` mode; no infrastructure setup).
- T7.2 Job repository and status model, monotonic progress, cooperative cancellation token.
- T7.3 Task wrappers: `profile_dataset`, `assess_dataset`, `materialize_version`, `generate_report`, `snapshot_version`. Payloads carry ids only, never secrets.
- T7.4 Idempotency: same `idempotency_key` returns the existing job.
- T7.5 `ConcurrencyLimiter` port with an in-memory implementation plus a PostgreSQL advisory-lock implementation: max N parallel jobs per source (default 3).
- T7.6 Pipelines as small state machines: after "version created" -> assess -> snapshot; after upload -> register -> profile (optional).
- T7.7 Retry policy: only transient errors (connection reset, deadlock), exponential backoff with a cap; validation and permission errors never retry.
- T7.8 `api.py`: get job, cancel job (polling only; no websockets).
Edge cases (tests required): duplicate submit; worker killed mid-run -> job becomes FAILED after a timeout, never stays RUNNING; cancel before start, mid-run and after finish; cancelled job leaves no partial results; progress never goes backwards; per-source cap holds under 50 concurrent submissions; poison job does not block the queue; pipeline resumes after a failure at step 2 without redoing step 1; unknown job id -> 404; a job cannot be read from another workspace; time limits (soft warns, hard kills).
Kickoff: *"You are Team T7 (Jobs). Read AGENTS.md, ARCHITECTURE section 10, TEAMS T7, contracts. Worktree wt-t7, branch team/t7-jobs. Implement T7.1-T7.8 using fakes of the feature modules."*

---
## T8 API integration  (W2) — owns `src/dq/api`
Tasks
- T8.1 App factory, router mounting, dependency-injection `wiring.py` composing real adapters into services (and fakes in tests).
- T8.2 Middleware: request id, error envelope (`code, message, details, request_id`), security headers, strict CORS from env, body-size limits, rate limiting on login and connection test.
- T8.3 Auth dependency (cookie session -> `Principal`), `require(permission)` dependency, workspace resolution.
- T8.4 Conventions: pagination (`limit <= 200`), stable sort, stable `operationId`s, consistent 404 for foreign workspaces.
- T8.5 `scripts/export_openapi.py` writes `docs/openapi.json` for the frontend client.
- T8.6 Route audit test: every route requires authentication and declares a permission, except `/health` and `/auth/login`.
Edge cases: malformed JSON, wrong content type, oversized upload (rejected before buffering), huge `limit`, unicode in paths, trailing slashes, HEAD/OPTIONS, expired session mid-request, CORS with credentials and an unknown origin, no stack traces in any error body, request id echoed.
Kickoff: *"You are Team T8 (API). Read AGENTS.md, TEAMS T8, and the public API of every module. Worktree wt-t8, branch team/t8-api. Wire everything; do not add business logic."*

---
## T9 Frontend, minimal  (W2) — owns `frontend/`
Tasks
- T9.1 Vite + React + TypeScript, Tailwind default palette (the Figma tokens are stock Tailwind slate/blue/green/red/amber), TanStack Query, React Router.
- T9.2 App shell: sidebar with the 8-step workflow, top bar with active connection and environment badge, workspace switcher.
- T9.3 Typed client generated from `docs/openapi.json` (`openapi-typescript`, `openapi-fetch`), error-code -> message map.
- T9.4 Pages: **Login**, **Connect** (form, test, save, saved list, "Soon" chips for MySQL/SQL Server, file upload), **Discover** (server-paged table list, column panel). Other six routes render a clear "coming next" placeholder.
- T9.5 States from the design: empty, loading with progress, error with retry, toasts, form validation.
- T9.6 MSW mocks and Vitest tests for the three pages.
Edge cases: 401 -> login redirect and return; 403 and 404 screens; no tokens in `localStorage`; double-submit protection on Test/Save; long names truncate with title; polling stops on unmount; unknown error code shows a safe generic message; keyboard focus and labels on form fields.
Kickoff: *"You are Team T9 (Frontend, minimal). Read AGENTS.md, TEAMS T9 and docs/openapi.json. Worktree wt-t9, branch team/t9-frontend. Build only what T9.1-T9.6 list."*

---
## T10b Integration and hardening  (W2-W3)
- T10.4 Property tests: Polars vs SQL (via DuckDB) equivalence for every `PredicateOp` and every `FixHandler`.
- T10.5 Tenant isolation test: two workspaces, every endpoint, no cross-reads or writes.
- T10.6 **Vertical slice test** (ARCHITECTURE section 3) through the real API with fakes for external IO.
- T10.7 Security gate script: bandit, pip-audit, grep for forbidden deployment files, logs scanned for secrets after the slice test, route audit.
- T10.8 Optional benchmark `make bench` (`@slow`): generate a 5M-row table in a PostgreSQL you run, profile and assess it, report timings and peak memory.
Kickoff: *"You are Team T10b. All W1 branches are merged. Read TEAMS T10b and ARCHITECTURE section 3. Deliver T10.4-T10.8 and file defects as `docs/defects/NNN.md` for the owning team."*
