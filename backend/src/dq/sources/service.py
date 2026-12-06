"""Sources and Catalog application service (T2.1-T2.11)."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

import polars as pl
from pydantic import Field, SecretStr

from dq.contracts.enums import Environment, ErrorCode, Permission, SourceKind
from dq.contracts.models import (
    DTO,
    AuditEvent,
    ColumnInfo,
    ConnectionTestResult,
    DatasetRef,
    Id,
    Page,
    Principal,
    Relationship,
    TableInfo,
)
from dq.contracts.ports import AuditLog, Authorizer, Clock, SecretVault, SourceConnector
from dq.platform.errors import AppError
from dq.platform.ids import new_id
from dq.sources.adapters.file_ingest import IngestOptions, IngestResult, ingest_file
from dq.sources.adapters.postgres import PostgresConfig, PostgresConnector
from dq.sources.adapters.repo import SourcesRepository
from dq.sources.domain.host_policy import HostPolicyConfig
from dq.sources.domain.relationships import infer_relationships
from dq.sources.domain.row_key import (
    RowKeyResolution,
    resolve_row_key,
    validate_row_key_uniqueness,
)
from dq.sources.models import ConnectionRecord, DatasetRecord, UploadRecord


class ConnectionCreate(DTO):
    name: str
    kind: SourceKind = SourceKind.POSTGRESQL
    environment: Environment = Environment.DEVELOPMENT
    host: str | None = None
    port: int | None = 5432
    database: str | None = None
    username: str | None = None
    password: SecretStr | None = None
    require_ssl: bool = True
    verify_cert: bool = True
    ssl_ca_pem: str | None = None
    statement_timeout_ms: int = Field(default=30_000, ge=100, le=600_000)
    idle_timeout_ms: int = Field(default=60_000, ge=100, le=600_000)
    application_name: str = "dq-workbench"
    block_write_privileges: bool = False


class ConnectionView(DTO):
    """Public connection representation; never contains secrets."""

    id: Id
    workspace_id: Id
    name: str
    kind: SourceKind
    environment: Environment
    host: str | None = None
    port: int | None = None
    database: str | None = None
    username: str | None = None
    require_ssl: bool = True
    verify_cert: bool = True
    statement_timeout_ms: int = 30_000
    idle_timeout_ms: int = 60_000
    application_name: str = "dq-workbench"
    block_write_privileges: bool = False


class UploadView(DTO):
    id: Id
    workspace_id: Id
    filename: str
    content_hash: str
    format: str
    size_bytes: int
    row_count: int
    column_count: int
    reused: bool = False


class DatasetView(DTO):
    id: Id
    workspace_id: Id
    name: str
    source_id: Id
    kind: SourceKind
    relation: str
    environment: Environment
    current_version_id: Id
    row_key: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class QueryPreviewResult(DTO):
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int


ConnectorFactory = Callable[[ConnectionRecord, str], SourceConnector]


def _workspace_id(principal: Principal) -> str:
    if not principal.workspace_id:
        raise AppError(ErrorCode.VALIDATION_ERROR, "Principal must have an active workspace_id")
    return principal.workspace_id


def _to_connection_view(rec: ConnectionRecord) -> ConnectionView:
    return ConnectionView(
        id=rec.id,
        workspace_id=rec.workspace_id,
        name=rec.name,
        kind=SourceKind(rec.kind),
        environment=Environment(rec.environment),
        host=rec.host,
        port=rec.port,
        database=rec.database,
        username=rec.username,
        require_ssl=rec.require_ssl,
        verify_cert=rec.verify_cert,
        statement_timeout_ms=rec.statement_timeout_ms,
        idle_timeout_ms=rec.idle_timeout_ms,
        application_name=rec.application_name,
        block_write_privileges=rec.block_write_privileges,
    )


class SourcesService:
    """Orchestrates connection management, catalog reflection, uploads, and dataset registration."""

    def __init__(
        self,
        *,
        repo: SourcesRepository,
        vault: SecretVault,
        authorizer: Authorizer,
        audit: AuditLog,
        clock: Clock,
        data_dir: Path,
        host_policy: HostPolicyConfig | None = None,
        connector_factory: ConnectorFactory | None = None,
        max_upload_mb: int = 250,
        max_excel_upload_mb: int = 50,
        max_query_rows: int = 10_000,
        query_timeout_s: int = 30,
        on_dataset_registered: Callable[[Principal, DatasetView], None] | None = None,
    ) -> None:
        self._repo = repo
        self._vault = vault
        self._auth = authorizer
        self._audit = audit
        self._clock = clock
        self._data_dir = data_dir
        self._host_policy = host_policy or HostPolicyConfig()
        self._connector_factory = connector_factory or self._default_connector
        self._max_upload_mb = max_upload_mb
        self._max_excel_upload_mb = max_excel_upload_mb
        self._max_query_rows = max_query_rows
        self._query_timeout_s = query_timeout_s
        self._on_dataset_registered = on_dataset_registered

    def _default_connector(self, rec: ConnectionRecord, password: str) -> SourceConnector:
        cfg = PostgresConfig(
            connection_id=rec.id,
            host=rec.host or "",
            port=rec.port or 5432,
            database=rec.database or "",
            username=rec.username or "",
            password=password,
            require_ssl=rec.require_ssl,
            verify_cert=rec.verify_cert,
            ssl_ca_pem=rec.ssl_ca_pem,
            statement_timeout_ms=rec.statement_timeout_ms,
            idle_timeout_ms=rec.idle_timeout_ms,
            application_name=rec.application_name,
            host_policy=self._host_policy,
        )
        return PostgresConnector(cfg)

    def _connector_for(self, rec: ConnectionRecord) -> SourceConnector:
        password = self._vault.decrypt(rec.encrypted_password) if rec.encrypted_password else ""
        return self._connector_factory(rec, password)

    def _record_audit(
        self,
        principal: Principal,
        action: str,
        target_type: str,
        target_id: Id | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self._audit.record(
            AuditEvent(
                event_id=new_id(),
                at=self._clock.now(),
                actor_id=principal.user_id,
                workspace_id=principal.workspace_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail=detail or {},
            )
        )

    # -------------------------------------------------------------- connections
    def create_connection(self, principal: Principal, data: ConnectionCreate) -> ConnectionView:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.CONNECTION_MANAGE, environment=data.environment)

        enc_pw = (
            self._vault.encrypt(data.password.get_secret_value())
            if data.password is not None
            else None
        )
        rec = ConnectionRecord(
            id=new_id(),
            workspace_id=ws_id,
            name=data.name,
            kind=data.kind.value,
            environment=data.environment.value,
            host=data.host,
            port=data.port,
            database=data.database,
            username=data.username,
            encrypted_password=enc_pw,
            require_ssl=data.require_ssl,
            verify_cert=data.verify_cert,
            ssl_ca_pem=data.ssl_ca_pem,
            statement_timeout_ms=data.statement_timeout_ms,
            idle_timeout_ms=data.idle_timeout_ms,
            application_name=data.application_name,
            block_write_privileges=data.block_write_privileges,
        )
        saved = self._repo.create_connection(rec)
        self._record_audit(
            principal,
            "connection.created",
            "connection",
            saved.id,
            {"name": saved.name, "kind": saved.kind, "environment": saved.environment},
        )
        return _to_connection_view(saved)

    def get_connection(self, principal: Principal, connection_id: Id) -> ConnectionView:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        return _to_connection_view(self._repo.get_connection(ws_id, connection_id))

    def list_connections(
        self, principal: Principal, *, offset: int = 0, limit: int = 50
    ) -> Page[ConnectionView]:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        page = self._repo.list_connections(ws_id, offset=offset, limit=limit)
        return Page(
            items=[_to_connection_view(r) for r in page.items],
            total=page.total,
            offset=page.offset,
            limit=page.limit,
        )

    def delete_connection(self, principal: Principal, connection_id: Id) -> None:
        ws_id = _workspace_id(principal)
        rec = self._repo.get_connection(ws_id, connection_id)
        self._auth.require(
            principal, Permission.CONNECTION_MANAGE, environment=Environment(rec.environment)
        )
        self._repo.delete_connection(ws_id, connection_id)
        self._record_audit(principal, "connection.deleted", "connection", connection_id)

    def test_connection(self, principal: Principal, connection_id: Id) -> ConnectionTestResult:
        ws_id = _workspace_id(principal)
        rec = self._repo.get_connection(ws_id, connection_id)
        self._auth.require(
            principal, Permission.CONNECTION_MANAGE, environment=Environment(rec.environment)
        )
        connector = self._connector_for(rec)
        result = connector.test()
        if result.ok and result.has_write_privileges and rec.block_write_privileges:
            return result.model_copy(
                update={
                    "ok": False,
                    "error_code": ErrorCode.SOURCE_NOT_READ_ONLY.value,
                    "error_message": "Source user holds write privileges and policy blocks them",
                }
            )
        self._record_audit(
            principal,
            "connection.tested",
            "connection",
            connection_id,
            {"ok": result.ok, "error_code": result.error_code},
        )
        return result

    # ------------------------------------------------------------------ catalog
    def refresh_catalog(
        self,
        principal: Principal,
        connection_id: Id,
        *,
        include_inferred_relationships: bool = True,
    ) -> int:
        ws_id = _workspace_id(principal)
        rec = self._repo.get_connection(ws_id, connection_id)
        self._auth.require(
            principal, Permission.CONNECTION_MANAGE, environment=Environment(rec.environment)
        )
        connector = self._connector_for(rec)
        table_entries: list[tuple[TableInfo, str, list[ColumnInfo]]] = []
        cols_by_table: dict[str, list[ColumnInfo]] = {}

        offset = 0
        page_size = 200
        while True:
            if isinstance(connector, PostgresConnector):
                page, kinds = connector.list_tables_with_kinds(
                    schema=None, search=None, sort="name", offset=offset, limit=page_size
                )
            else:
                page = connector.list_tables(
                    schema=None, search=None, sort="name", offset=offset, limit=page_size
                )
                kinds = {}
            for tbl in page.items:
                cols = connector.columns(tbl.schema_name, tbl.name)
                kind = kinds.get((tbl.schema_name, tbl.name), "table")
                table_entries.append((tbl, kind, cols))
                cols_by_table[f"{tbl.schema_name}.{tbl.name}"] = cols
            offset += len(page.items)
            if offset >= page.total or not page.items:
                break

        declared = connector.relationships()
        all_rels = infer_relationships(
            cols_by_table, declared, include_inferred=include_inferred_relationships
        )
        self._repo.replace_catalog(
            connection_id,
            tables=table_entries,
            relationships=all_rels,
            reflected_at=self._clock.now(),
        )
        self._record_audit(
            principal,
            "catalog.refreshed",
            "connection",
            connection_id,
            {"tables": len(table_entries), "relationships": len(all_rels)},
        )
        return len(table_entries)

    def list_catalog_tables(
        self,
        principal: Principal,
        connection_id: Id,
        *,
        schema: str | None = None,
        search: str | None = None,
        sort: str = "name",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[TableInfo]:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        self._repo.get_connection(ws_id, connection_id)
        return self._repo.list_catalog_tables(
            connection_id,
            schema=schema,
            search=search,
            sort=sort,
            offset=offset,
            limit=limit,
        )

    def get_catalog_columns(
        self, principal: Principal, connection_id: Id, schema_name: str, table_name: str
    ) -> list[ColumnInfo]:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        self._repo.get_connection(ws_id, connection_id)
        return self._repo.get_catalog_columns(connection_id, schema_name, table_name)

    def list_relationships(
        self,
        principal: Principal,
        connection_id: Id,
        *,
        schema: str | None = None,
        include_inferred: bool = True,
    ) -> list[Relationship]:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        self._repo.get_connection(ws_id, connection_id)
        return self._repo.list_catalog_relationships(
            connection_id, schema=schema, include_inferred=include_inferred
        )

    # ------------------------------------------------------------------ uploads
    def upload_file(
        self,
        principal: Principal,
        *,
        filename: str,
        chunks: Iterable[bytes],
        options: IngestOptions | None = None,
        on_duplicate: Literal["reuse", "new_version", "error"] = "reuse",
    ) -> UploadView:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_REGISTER)

        opts = options or IngestOptions(
            max_upload_mb=self._max_upload_mb,
            max_excel_upload_mb=self._max_excel_upload_mb,
        )
        upload_id = new_id()
        upload_dir = self._data_dir / "uploads" / ws_id
        result: IngestResult = ingest_file(
            filename=filename,
            chunks=chunks,
            output_dir=upload_dir,
            upload_id=upload_id,
            options=opts,
        )

        existing = self._repo.find_upload_by_hash(ws_id, result.content_hash)
        if existing is not None:
            if on_duplicate == "error":
                result.parquet_path.unlink(missing_ok=True)
                raise AppError(
                    ErrorCode.CONFLICT,
                    "Identical file has already been uploaded",
                    {"existing_upload_id": existing.id},
                )
            if on_duplicate == "reuse":
                result.parquet_path.unlink(missing_ok=True)
                return UploadView(
                    id=existing.id,
                    workspace_id=existing.workspace_id,
                    filename=existing.filename,
                    content_hash=existing.content_hash,
                    format=existing.format,
                    size_bytes=existing.size_bytes,
                    row_count=existing.row_count,
                    column_count=existing.column_count,
                    reused=True,
                )

        rec = UploadRecord(
            id=upload_id,
            workspace_id=ws_id,
            filename=result.filename,
            content_hash=result.content_hash,
            format=result.format,
            size_bytes=result.size_bytes,
            parquet_path=str(result.parquet_path),
            row_count=result.row_count,
            column_count=result.column_count,
            encoding=result.encoding,
            delimiter=result.delimiter,
        )
        saved = self._repo.create_upload(rec)
        self._record_audit(
            principal,
            "upload.created",
            "upload",
            saved.id,
            {"filename": saved.filename, "format": saved.format, "rows": saved.row_count},
        )
        return UploadView(
            id=saved.id,
            workspace_id=saved.workspace_id,
            filename=saved.filename,
            content_hash=saved.content_hash,
            format=saved.format,
            size_bytes=saved.size_bytes,
            row_count=saved.row_count,
            column_count=saved.column_count,
            reused=False,
        )

    # ----------------------------------------------------------------- datasets
    def register_dataset(
        self,
        principal: Principal,
        *,
        name: str,
        source_id: Id,
        kind: SourceKind,
        relation: str,
        environment: Environment = Environment.DEVELOPMENT,
        row_key: list[str] | None = None,
        upload_id: Id | None = None,
    ) -> DatasetView:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_REGISTER, environment=environment)

        resolved_relation = relation
        columns: list[ColumnInfo] = []
        if kind == SourceKind.FILE:
            if upload_id is not None:
                up = self._repo.get_upload(ws_id, upload_id)
                resolved_relation = up.parquet_path
            schema = pl.scan_parquet(resolved_relation).collect_schema()
            columns = [ColumnInfo(name=col, data_type=str(dt)) for col, dt in schema.items()]
        else:
            self._repo.get_connection(ws_id, source_id)
            if "." in relation:
                sch, tbl = relation.split(".", 1)
                columns = self._repo.get_catalog_columns(source_id, sch, tbl)

        resolution: RowKeyResolution = resolve_row_key(columns, user_keys=row_key)
        dataset_id = new_id()
        version_id = new_id()
        rec = DatasetRecord(
            id=dataset_id,
            workspace_id=ws_id,
            name=name,
            source_id=source_id,
            kind=kind.value,
            relation=resolved_relation,
            environment=environment.value,
            current_version_id=version_id,
            upload_id=upload_id,
        )
        saved = self._repo.create_dataset(rec, resolution.columns, resolution.source)
        self._record_audit(
            principal,
            "dataset.registered",
            "dataset",
            saved.id,
            {"name": saved.name, "kind": saved.kind, "row_key": resolution.columns},
        )
        view = DatasetView(
            id=saved.id,
            workspace_id=saved.workspace_id,
            name=saved.name,
            source_id=saved.source_id,
            kind=SourceKind(saved.kind),
            relation=saved.relation,
            environment=Environment(saved.environment),
            current_version_id=saved.current_version_id,
            row_key=resolution.columns,
            warnings=resolution.warnings,
        )
        if self._on_dataset_registered is not None:
            self._on_dataset_registered(principal, view)
        return view

    def get_dataset(self, principal: Principal, dataset_id: Id) -> DatasetRef:
        ws_id = _workspace_id(principal)
        self._auth.require(principal, Permission.DATASET_READ)
        rec = self._repo.get_dataset(ws_id, dataset_id)
        rk = self._repo.get_dataset_row_key(rec.id)
        return DatasetRef(
            dataset_id=rec.id,
            version_id=rec.current_version_id,
            source_id=rec.source_id,
            kind=SourceKind(rec.kind),
            relation=rec.relation,
            row_key=rk,
            environment=Environment(rec.environment),
        )

    def set_row_key(
        self,
        principal: Principal,
        dataset_id: Id,
        columns: list[str],
    ) -> DatasetView:
        ws_id = _workspace_id(principal)
        rec = self._repo.get_dataset(ws_id, dataset_id)
        self._auth.require(
            principal, Permission.DATASET_REGISTER, environment=Environment(rec.environment)
        )

        warnings: list[str] = []
        if rec.kind == SourceKind.FILE:
            df = pl.scan_parquet(rec.relation).head(5000).collect()
            col_infos = [ColumnInfo(name=c, data_type=str(dt)) for c, dt in df.schema.items()]
            resolution = resolve_row_key(col_infos, user_keys=columns)
            warnings = validate_row_key_uniqueness(df, resolution.columns)
        elif "." in rec.relation:
            sch, tbl = rec.relation.split(".", 1)
            col_infos = self._repo.get_catalog_columns(rec.source_id, sch, tbl)
            resolution = resolve_row_key(col_infos, user_keys=columns)
        else:
            resolution = RowKeyResolution(columns=list(columns), source="user", warnings=[])

        self._repo.set_dataset_row_key(rec.id, resolution.columns, resolution.source)
        self._record_audit(
            principal,
            "dataset.row_key_updated",
            "dataset",
            rec.id,
            {"row_key": resolution.columns, "warnings": warnings},
        )
        return DatasetView(
            id=rec.id,
            workspace_id=rec.workspace_id,
            name=rec.name,
            source_id=rec.source_id,
            kind=SourceKind(rec.kind),
            relation=rec.relation,
            environment=Environment(rec.environment),
            current_version_id=rec.current_version_id,
            row_key=resolution.columns,
            warnings=warnings,
        )

    # ------------------------------------------------------------ query preview
    def preview_query(
        self,
        principal: Principal,
        connection_id: Id,
        sql: str,
        *,
        limit: int = 100,
    ) -> QueryPreviewResult:
        ws_id = _workspace_id(principal)
        rec = self._repo.get_connection(ws_id, connection_id)
        self._auth.require(
            principal, Permission.QUERY_RUN, environment=Environment(rec.environment)
        )
        effective_limit = min(max(1, limit), self._max_query_rows)
        connector = self._connector_for(rec)
        df = connector.run_readonly(
            sql,
            limit=effective_limit,
            timeout_s=self._query_timeout_s,
            trusted=False,
        )
        self._record_audit(
            principal,
            "query.previewed",
            "connection",
            connection_id,
            {"row_count": df.height},
        )
        return QueryPreviewResult(
            columns=list(df.columns),
            rows=df.to_dicts(),
            row_count=df.height,
        )
