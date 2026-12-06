"""SQLAlchemy repository for sources metadata tables."""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from dq.contracts.models import ColumnInfo, Page, Relationship, TableInfo
from dq.platform.errors import conflict, not_found
from dq.platform.ids import new_id
from dq.sources.domain.catalog_types import is_profilable_type
from dq.sources.models import (
    CatalogColumnRecord,
    CatalogRelationshipRecord,
    CatalogTableRecord,
    ConnectionRecord,
    DatasetRecord,
    DatasetRowKeyRecord,
    UploadRecord,
)


class SourcesRepository:
    """Persistence adapter for connections, catalog cache, uploads, and datasets."""

    def __init__(self, session: Session) -> None:
        self._session = session

    # -------------------------------------------------------------- connections
    def create_connection(self, record: ConnectionRecord) -> ConnectionRecord:
        existing = self._session.scalar(
            select(ConnectionRecord).where(
                ConnectionRecord.workspace_id == record.workspace_id,
                ConnectionRecord.name == record.name,
            )
        )
        if existing is not None:
            raise conflict(f"Connection '{record.name}' already exists in workspace")
        self._session.add(record)
        self._session.flush()
        return record

    def get_connection(self, workspace_id: str, connection_id: str) -> ConnectionRecord:
        rec = self._session.scalar(
            select(ConnectionRecord).where(
                ConnectionRecord.id == connection_id,
                ConnectionRecord.workspace_id == workspace_id,
            )
        )
        if rec is None:
            raise not_found("connection", connection_id)
        return rec

    def list_connections(
        self, workspace_id: str, *, offset: int = 0, limit: int = 50
    ) -> Page[ConnectionRecord]:
        base = select(ConnectionRecord).where(ConnectionRecord.workspace_id == workspace_id)
        total = self._session.scalar(select(func.count()).select_from(base.subquery())) or 0
        items = list(
            self._session.scalars(base.order_by(ConnectionRecord.name).offset(offset).limit(limit))
        )
        return Page(items=items, total=total, offset=offset, limit=limit)

    def delete_connection(self, workspace_id: str, connection_id: str) -> None:
        rec = self.get_connection(workspace_id, connection_id)
        self._session.delete(rec)
        self._session.flush()

    # ------------------------------------------------------------------ catalog
    def replace_catalog(
        self,
        connection_id: str,
        *,
        tables: list[tuple[TableInfo, str, list[ColumnInfo]]],
        relationships: list[Relationship],
        reflected_at: datetime,
    ) -> None:
        """Replace cached catalog tables, columns, and relationships for a connection."""
        self._session.execute(
            delete(CatalogTableRecord).where(CatalogTableRecord.connection_id == connection_id)
        )
        self._session.execute(
            delete(CatalogRelationshipRecord).where(
                CatalogRelationshipRecord.connection_id == connection_id
            )
        )
        self._session.flush()

        for table_info, table_kind, cols in tables:
            table_rec = CatalogTableRecord(
                id=new_id(),
                connection_id=connection_id,
                schema_name=table_info.schema_name,
                table_name=table_info.name,
                table_kind=table_kind,
                row_estimate=table_info.row_estimate,
                size_bytes=table_info.size_bytes,
                column_count=table_info.column_count
                if table_info.column_count is not None
                else len(cols),
                reflected_at=reflected_at,
            )
            self._session.add(table_rec)
            for idx, col in enumerate(cols, start=1):
                col_rec = CatalogColumnRecord(
                    id=new_id(),
                    table_id=table_rec.id,
                    name=col.name,
                    ordinal_position=idx,
                    data_type=col.data_type,
                    nullable=col.nullable,
                    is_pk=col.is_pk,
                    is_unique=col.is_unique,
                    is_fk=col.is_fk,
                    references=col.references,
                    is_profilable=is_profilable_type(col.data_type),
                )
                self._session.add(col_rec)

        for rel in relationships:
            self._session.add(
                CatalogRelationshipRecord(
                    id=new_id(),
                    connection_id=connection_id,
                    from_table=rel.from_table,
                    from_columns_json=json.dumps(rel.from_columns),
                    to_table=rel.to_table,
                    to_columns_json=json.dumps(rel.to_columns),
                    inferred=rel.inferred,
                )
            )
        self._session.flush()

    def list_catalog_tables(
        self,
        connection_id: str,
        *,
        schema: str | None = None,
        search: str | None = None,
        sort: str = "name",
        offset: int = 0,
        limit: int = 50,
    ) -> Page[TableInfo]:
        stmt = select(CatalogTableRecord).where(CatalogTableRecord.connection_id == connection_id)
        if schema:
            stmt = stmt.where(CatalogTableRecord.schema_name == schema)
        if search:
            stmt = stmt.where(CatalogTableRecord.table_name.ilike(f"%{search}%"))

        total = self._session.scalar(select(func.count()).select_from(stmt.subquery())) or 0

        if sort == "rows":
            stmt = stmt.order_by(
                CatalogTableRecord.row_estimate.desc().nulls_last(),
                CatalogTableRecord.schema_name,
                CatalogTableRecord.table_name,
            )
        elif sort == "size":
            stmt = stmt.order_by(
                CatalogTableRecord.size_bytes.desc().nulls_last(),
                CatalogTableRecord.schema_name,
                CatalogTableRecord.table_name,
            )
        else:
            stmt = stmt.order_by(CatalogTableRecord.schema_name, CatalogTableRecord.table_name)

        rows = list(self._session.scalars(stmt.offset(offset).limit(limit)))
        items = [
            TableInfo(
                schema_name=r.schema_name,
                name=r.table_name,
                row_estimate=r.row_estimate,
                size_bytes=r.size_bytes,
                column_count=r.column_count,
            )
            for r in rows
        ]
        return Page(items=items, total=total, offset=offset, limit=limit)

    def get_catalog_columns(
        self, connection_id: str, schema_name: str, table_name: str
    ) -> list[ColumnInfo]:
        table_rec = self._session.scalar(
            select(CatalogTableRecord).where(
                CatalogTableRecord.connection_id == connection_id,
                CatalogTableRecord.schema_name == schema_name,
                CatalogTableRecord.table_name == table_name,
            )
        )
        if table_rec is None:
            raise not_found("catalog_table", f"{schema_name}.{table_name}")
        cols = list(
            self._session.scalars(
                select(CatalogColumnRecord)
                .where(CatalogColumnRecord.table_id == table_rec.id)
                .order_by(CatalogColumnRecord.ordinal_position)
            )
        )
        return [
            ColumnInfo(
                name=c.name,
                data_type=c.data_type,
                nullable=c.nullable,
                is_pk=c.is_pk,
                is_unique=c.is_unique,
                is_fk=c.is_fk,
                references=c.references,
            )
            for c in cols
        ]

    def list_catalog_relationships(
        self, connection_id: str, *, schema: str | None = None, include_inferred: bool = True
    ) -> list[Relationship]:
        stmt = select(CatalogRelationshipRecord).where(
            CatalogRelationshipRecord.connection_id == connection_id
        )
        if not include_inferred:
            stmt = stmt.where(CatalogRelationshipRecord.inferred.is_(False))
        rows = list(self._session.scalars(stmt))
        rels = [
            Relationship(
                from_table=r.from_table,
                from_columns=json.loads(r.from_columns_json),
                to_table=r.to_table,
                to_columns=json.loads(r.to_columns_json),
                inferred=r.inferred,
            )
            for r in rows
        ]
        if schema:
            prefix = f"{schema}."
            rels = [
                r for r in rels if r.from_table.startswith(prefix) or r.to_table.startswith(prefix)
            ]
        return rels

    # ------------------------------------------------------------------ uploads
    def find_upload_by_hash(self, workspace_id: str, content_hash: str) -> UploadRecord | None:
        return self._session.scalar(
            select(UploadRecord).where(
                UploadRecord.workspace_id == workspace_id,
                UploadRecord.content_hash == content_hash,
            )
        )

    def create_upload(self, record: UploadRecord) -> UploadRecord:
        self._session.add(record)
        self._session.flush()
        return record

    def get_upload(self, workspace_id: str, upload_id: str) -> UploadRecord:
        rec = self._session.scalar(
            select(UploadRecord).where(
                UploadRecord.id == upload_id,
                UploadRecord.workspace_id == workspace_id,
            )
        )
        if rec is None:
            raise not_found("upload", upload_id)
        return rec

    # ----------------------------------------------------------------- datasets
    def create_dataset(
        self, record: DatasetRecord, row_key: list[str], row_key_source: str
    ) -> DatasetRecord:
        existing = self._session.scalar(
            select(DatasetRecord).where(
                DatasetRecord.workspace_id == record.workspace_id,
                DatasetRecord.name == record.name,
            )
        )
        if existing is not None:
            raise conflict(f"Dataset '{record.name}' already exists in workspace")
        self._session.add(record)
        self._session.flush()
        self._session.add(
            DatasetRowKeyRecord(
                id=new_id(),
                dataset_id=record.id,
                columns_json=json.dumps(row_key),
                source=row_key_source,
            )
        )
        self._session.flush()
        return record

    def get_dataset(self, workspace_id: str, dataset_id: str) -> DatasetRecord:
        rec = self._session.scalar(
            select(DatasetRecord).where(
                DatasetRecord.id == dataset_id,
                DatasetRecord.workspace_id == workspace_id,
            )
        )
        if rec is None:
            raise not_found("dataset", dataset_id)
        return rec

    def set_dataset_row_key(
        self, dataset_id: str, columns: list[str], source: str
    ) -> DatasetRowKeyRecord:
        rec = self._session.scalar(
            select(DatasetRowKeyRecord).where(DatasetRowKeyRecord.dataset_id == dataset_id)
        )
        if rec is None:
            rec = DatasetRowKeyRecord(
                id=new_id(),
                dataset_id=dataset_id,
                columns_json=json.dumps(columns),
                source=source,
            )
            self._session.add(rec)
        else:
            rec.columns_json = json.dumps(columns)
            rec.source = source
        self._session.flush()
        return rec

    def get_dataset_row_key(self, dataset_id: str) -> list[str]:
        rec = self._session.scalar(
            select(DatasetRowKeyRecord).where(DatasetRowKeyRecord.dataset_id == dataset_id)
        )
        if rec is None:
            return []
        return list(json.loads(rec.columns_json))
