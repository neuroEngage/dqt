"""FastAPI router for Sources and Catalog (T2.11)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import Field

from dq.contracts.enums import Environment, SourceKind
from dq.contracts.models import (
    DTO,
    ColumnInfo,
    ConnectionTestResult,
    DatasetRef,
    Id,
    Page,
    Principal,
    Relationship,
    TableInfo,
)
from dq.sources.adapters.file_ingest import IngestOptions
from dq.sources.service import (
    ConnectionCreate,
    ConnectionView,
    DatasetView,
    QueryPreviewResult,
    SourcesService,
    UploadView,
)


class DatasetRegisterRequest(DTO):
    name: str
    source_id: Id
    kind: SourceKind
    relation: str
    environment: Environment = Environment.DEVELOPMENT
    row_key: list[str] | None = None
    upload_id: Id | None = None


class RowKeySetRequest(DTO):
    columns: list[str] = Field(min_length=1)


class QueryPreviewRequest(DTO):
    sql: str
    limit: int = Field(default=100, ge=1, le=10_000)


def build_sources_router(
    get_service: Callable[[], SourcesService],
    get_principal: Callable[[], Principal],
) -> APIRouter:
    """Build the FastAPI router for connections, catalog, uploads, datasets, and query preview."""
    router = APIRouter(prefix="/sources", tags=["sources"])

    @router.post("/connections", response_model=ConnectionView)
    def create_connection(
        body: ConnectionCreate,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> ConnectionView:
        return svc.create_connection(principal, body)

    @router.get("/connections", response_model=Page[ConnectionView])
    def list_connections(
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=200),
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> Page[ConnectionView]:
        return svc.list_connections(principal, offset=offset, limit=limit)

    @router.get("/connections/{connection_id}", response_model=ConnectionView)
    def get_connection(
        connection_id: Id,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> ConnectionView:
        return svc.get_connection(principal, connection_id)

    @router.delete("/connections/{connection_id}", status_code=204)
    def delete_connection(
        connection_id: Id,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> None:
        svc.delete_connection(principal, connection_id)

    @router.post("/connections/{connection_id}/test", response_model=ConnectionTestResult)
    def test_connection(
        connection_id: Id,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> ConnectionTestResult:
        return svc.test_connection(principal, connection_id)

    @router.post("/connections/{connection_id}/catalog/refresh")
    def refresh_catalog(
        connection_id: Id,
        include_inferred: bool = Query(default=True),
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> dict[str, int]:
        count = svc.refresh_catalog(
            principal, connection_id, include_inferred_relationships=include_inferred
        )
        return {"tables_reflected": count}

    @router.get("/connections/{connection_id}/catalog/tables", response_model=Page[TableInfo])
    def list_catalog_tables(  # noqa: PLR0917
        connection_id: Id,
        schema: str | None = Query(default=None),
        search: str | None = Query(default=None),
        sort: str = Query(default="name", pattern="^(name|rows|size)$"),
        offset: int = Query(default=0, ge=0),
        limit: int = Query(default=50, ge=1, le=200),
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> Page[TableInfo]:
        return svc.list_catalog_tables(
            principal,
            connection_id,
            schema=schema,
            search=search,
            sort=sort,
            offset=offset,
            limit=limit,
        )

    @router.get(
        "/connections/{connection_id}/catalog/tables/{schema_name}/{table_name}/columns",
        response_model=list[ColumnInfo],
    )
    def get_catalog_columns(
        connection_id: Id,
        schema_name: str,
        table_name: str,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> list[ColumnInfo]:
        return svc.get_catalog_columns(principal, connection_id, schema_name, table_name)

    @router.get("/connections/{connection_id}/relationships", response_model=list[Relationship])
    def list_relationships(
        connection_id: Id,
        schema: str | None = Query(default=None),
        include_inferred: bool = Query(default=True),
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> list[Relationship]:
        return svc.list_relationships(
            principal, connection_id, schema=schema, include_inferred=include_inferred
        )

    @router.post("/uploads", response_model=UploadView)
    async def upload_file(  # noqa: PLR0917
        file: UploadFile = File(...),  # noqa: B008
        header_row: int = Query(default=1, ge=1),
        sheet_name: str | None = Query(default=None),
        delimiter: str | None = Query(default=None),
        on_duplicate: Literal["reuse", "new_version", "error"] = Query(default="reuse"),
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> UploadView:
        chunks: list[bytes] = []
        while True:
            chunk = await file.read(65_536)
            if not chunk:
                break
            chunks.append(chunk)
        opts = IngestOptions(
            header_row=header_row,
            sheet_name=sheet_name,
            delimiter=delimiter,
        )
        return svc.upload_file(
            principal,
            filename=file.filename or "upload.csv",
            chunks=chunks,
            options=opts,
            on_duplicate=on_duplicate,
        )

    @router.post("/datasets", response_model=DatasetView)
    def register_dataset(
        body: DatasetRegisterRequest,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> DatasetView:
        return svc.register_dataset(
            principal,
            name=body.name,
            source_id=body.source_id,
            kind=body.kind,
            relation=body.relation,
            environment=body.environment,
            row_key=body.row_key,
            upload_id=body.upload_id,
        )

    @router.get("/datasets/{dataset_id}", response_model=DatasetRef)
    def get_dataset(
        dataset_id: Id,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> DatasetRef:
        return svc.get_dataset(principal, dataset_id)

    @router.put("/datasets/{dataset_id}/row-key", response_model=DatasetView)
    def set_row_key(
        dataset_id: Id,
        body: RowKeySetRequest,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> DatasetView:
        return svc.set_row_key(principal, dataset_id, body.columns)

    @router.post("/connections/{connection_id}/query", response_model=QueryPreviewResult)
    def preview_query(
        connection_id: Id,
        body: QueryPreviewRequest,
        svc: SourcesService = Depends(get_service),  # noqa: B008
        principal: Principal = Depends(get_principal),  # noqa: B008
    ) -> QueryPreviewResult:
        return svc.preview_query(principal, connection_id, body.sql, limit=body.limit)

    return router
