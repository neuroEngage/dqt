# `dq.sources` — Sources and Catalog (T2)

## Purpose
Manages external data source connections (PostgreSQL and uploaded files), metadata catalog reflection and caching, relationship graph discovery, SQL query safety (`SQLGuard`), secret encryption (`FernetSecretVault`), file ingestion to Parquet, dataset registration, and read/sample access (`DefaultDatasetReader`).

## Public API
Exported from `dq.sources`:
- **Secrets**: `FernetSecretVault` (`MultiFernet` with key rotation)
- **Connectors & Reader**: `PostgresConnector`, `PostgresConfig`, `PoolManager`, `map_pg_error`, `DefaultDatasetReader`
- **Security & Domain**: `SQLGuard`, `HostPolicyConfig`, `ResolvedHost`, `resolve_and_validate_host`, `RowKeyResolution`, `resolve_row_key`, `validate_row_key_uniqueness`
- **File Ingest**: `ingest_file`, `IngestOptions`, `IngestResult`
- **Service & Repo**: `SourcesService`, `SourcesRepository`, `ConnectionCreate`, `ConnectionView`, `UploadView`, `DatasetView`, `QueryPreviewResult`
- **HTTP API**: `build_sources_router`

## Architecture & Decisions
1. **Pure `domain/`**: `host_policy.py`, `sql_guard.py`, `catalog_types.py`, `relationships.py`, `row_key.py`, and `file_validation.py` have zero dependencies on SQLAlchemy, FastAPI, psycopg, or filesystem I/O.
2. **DNS Rebinding Protection**: `resolve_and_validate_host()` resolves DNS once via `socket.getaddrinfo`, validates *all* returned IPs (blocking loopback, link-local/cloud metadata, multicast, unspecified, reserved, and private ranges unless allow-listed), and `PostgresConnector` pins `hostaddr=<resolved_ip>` while preserving `host=<hostname>` for TLS/SNI verification.
3. **Read-only PostgreSQL Sessions**: Every connection is built via `sqlalchemy.engine.URL.create` (safe for special characters and unicode in passwords), defaults to `sslmode=verify-full`, sets `default_transaction_read_only=on`, `statement_timeout`, `idle_in_transaction_session_timeout`, and `application_name`, and uses a bounded per-connection `PoolManager`.
4. **SQLGuard**: Uses `sqlglot` (Postgres dialect) to enforce a single `SELECT` (or set operation of `SELECT`s), rejecting DML/DDL, data-modifying CTEs, `SELECT INTO`, `FOR UPDATE/SHARE`, `COPY`, dangerous functions (`pg_sleep`, `pg_read_file`, `lo_*`, `dblink*`, `set_config`, `pg_terminate_backend`, etc.), comment-hidden multi-statements, and oversized queries, while clamping/inserting `LIMIT`.
5. **All-Text File Ingestion**: CSV/TSV, Excel (`fastexcel`), and JSON/NDJSON are parsed as `Utf8` text to preserve leading zeros and 19-digit integers, then written atomically to Parquet via temp file + `os.replace`. Zip-bomb checks cap `.xlsx` uncompressed size (250 MB) and compression ratio (100x).
6. **Workspace Isolation**: Repository queries scope every lookup by `workspace_id`, returning `NOT_FOUND` (404) for resources in other workspaces.
