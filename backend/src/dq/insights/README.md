# `dq.insights` — Snapshots, Comparisons, and Reports (T6)

## Purpose
Provides immutable version snapshots, user-defined saved SQL metrics, pure version-to-version comparison, deterministic report building, and HTML/PDF/CSV rendering.

## Public API (`dq.insights`)
- **Service**: `InsightsService`
- **Router**: `create_insights_router`
- **Persistence**: `InsightsRepo`, `InMemoryInsightsRepo`, `SqlAlchemyInsightsRepo`, `StoredSnapshot`, ORM models (`VersionSnapshotRow`, `SavedMetricRow`, `ReportRow`)
- **Pure Domain**: `compare_snapshots`, `build_report_model`, `prepare_saved_metric_sql`, `quote_relation`, `round_metric`
- **Domain Types**: `ComparisonOutput`, `HistogramOverlay`, `HistogramOverlayBin`, `MetricDirection`, `ReportFormat`, `ReportModel`, `SavedMetricSpec`, `IssueRegisterEntry`, `RemediationSummary`, `RowRemediationLogEntry`
- **Renderers**: `render_html`, `render_pdf`, `render_issues_csv`, `render_remediation_log_csv`, `sanitize_csv_cell`

## Key Design Decisions
1. **Snapshot Immutability**: `VersionSnapshot` is captured once per `version_id`; duplicate capture raises `CONFLICT` (409). Both `TableProfile` and `Assessment` are required and validated with explicit error messages naming what to run first.
2. **Saved Metric Safety**: User SQL is validated via `sqlglot` AST inspection (`prepare_saved_metric_sql`) to allow only a single `SELECT`/`UNION` statement with no DML/DDL/INTO, safely quotes `{{relation}}` via `sqlglot.exp.table_`, and executes through `SourceConnector.run_readonly(trusted=False)` with `limit=2` to enforce an exact 1x1 non-null finite numeric scalar (booleans rejected).
3. **Deterministic Reports & Consistent Rounding**: `round_metric` (2 decimals) is shared between `compare_snapshots` and `build_report_model`. Executive summaries are generated deterministically from numbers (no LLM). All timestamps are normalized to UTC ISO-8601 (`Z`).
4. **PDF & Security**: `render_html` uses Jinja2 autoescape with inline CSS and zero remote assets, supporting emoji and RTL (`dir="auto"`). `render_pdf` uses WeasyPrint with `deny_remote_url_fetcher` and raises a structured `AppError(INTERNAL)` if GTK/Pango native libraries are unavailable (e.g. on Windows without GTK). CSV exports prefix formula-triggering characters (`= + - @ \t \r`) with `'`.
5. **Permissions & Isolation**: `report:export_rows` is enforced for row-level remediation CSV export; `compare:run`, `report:generate`, and `report:read` guard their respective operations. Cross-workspace lookups return `NOT_FOUND` (404).
