"""SQLAlchemy ORM models owned by the sources module."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from dq.platform.db import Base, TimestampMixin


class ConnectionRecord(Base, TimestampMixin):
    """Registered data source connection (secrets stored encrypted)."""

    __tablename__ = "connections"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_connections_ws_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="development")
    host: Mapped[str | None] = mapped_column(String(512), nullable=True)
    port: Mapped[int | None] = mapped_column(Integer, nullable=True)
    database: Mapped[str | None] = mapped_column(String(256), nullable=True)
    username: Mapped[str | None] = mapped_column(String(256), nullable=True)
    encrypted_password: Mapped[str | None] = mapped_column(Text, nullable=True)
    require_ssl: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    verify_cert: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    ssl_ca_pem: Mapped[str | None] = mapped_column(Text, nullable=True)
    statement_timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=30_000)
    idle_timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=60_000)
    application_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="dq-workbench"
    )
    block_write_privileges: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    tables: Mapped[list[CatalogTableRecord]] = relationship(
        back_populates="connection", cascade="all, delete-orphan"
    )


class CatalogTableRecord(Base, TimestampMixin):
    """Cached table/view metadata for a connection."""

    __tablename__ = "catalog_tables"
    __table_args__ = (
        UniqueConstraint("connection_id", "schema_name", "table_name", name="uq_cat_table"),
        Index("ix_cat_tables_conn_schema", "connection_id", "schema_name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("connections.id", ondelete="CASCADE"), nullable=False
    )
    schema_name: Mapped[str] = mapped_column(String(256), nullable=False)
    table_name: Mapped[str] = mapped_column(String(256), nullable=False)
    table_kind: Mapped[str] = mapped_column(String(32), nullable=False, default="table")
    row_estimate: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    column_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    reflected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    connection: Mapped[ConnectionRecord] = relationship(back_populates="tables")
    columns: Mapped[list[CatalogColumnRecord]] = relationship(
        back_populates="table", cascade="all, delete-orphan"
    )


class CatalogColumnRecord(Base, TimestampMixin):
    """Cached column metadata for a catalog table."""

    __tablename__ = "catalog_columns"
    __table_args__ = (
        UniqueConstraint("table_id", "name", name="uq_cat_column"),
        Index("ix_cat_columns_table", "table_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    table_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("catalog_tables.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    ordinal_position: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    data_type: Mapped[str] = mapped_column(String(256), nullable=False)
    nullable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    is_pk: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_unique: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_fk: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    references: Mapped[str | None] = mapped_column(String(768), nullable=True)
    is_profilable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    table: Mapped[CatalogTableRecord] = relationship(back_populates="columns")


class CatalogRelationshipRecord(Base, TimestampMixin):
    """Cached declared or inferred relationships for a connection."""

    __tablename__ = "catalog_relationships"
    __table_args__ = (Index("ix_cat_rel_conn", "connection_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    connection_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("connections.id", ondelete="CASCADE"), nullable=False
    )
    from_table: Mapped[str] = mapped_column(String(512), nullable=False)
    from_columns_json: Mapped[str] = mapped_column(Text, nullable=False)
    to_table: Mapped[str] = mapped_column(String(512), nullable=False)
    to_columns_json: Mapped[str] = mapped_column(Text, nullable=False)
    inferred: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class UploadRecord(Base, TimestampMixin):
    """Uploaded file converted to Parquet."""

    __tablename__ = "uploads"
    __table_args__ = (Index("ix_uploads_ws_hash", "workspace_id", "content_hash"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    format: Mapped[str] = mapped_column(String(32), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    parquet_path: Mapped[str] = mapped_column(Text, nullable=False)
    row_count: Mapped[int] = mapped_column(BigInteger, nullable=False)
    column_count: Mapped[int] = mapped_column(Integer, nullable=False)
    encoding: Mapped[str | None] = mapped_column(String(64), nullable=True)
    delimiter: Mapped[str | None] = mapped_column(String(16), nullable=True)


class DatasetRecord(Base, TimestampMixin):
    """Registered dataset pointing to a file Parquet or a PostgreSQL table."""

    __tablename__ = "datasets"
    __table_args__ = (UniqueConstraint("workspace_id", "name", name="uq_datasets_ws_name"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    workspace_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    source_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    relation: Mapped[str] = mapped_column(Text, nullable=False)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="development")
    current_version_id: Mapped[str] = mapped_column(String(64), nullable=False)
    upload_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    row_key_record: Mapped[DatasetRowKeyRecord | None] = relationship(
        back_populates="dataset", cascade="all, delete-orphan", uselist=False
    )


class DatasetRowKeyRecord(Base, TimestampMixin):
    """Configured row key for a registered dataset."""

    __tablename__ = "dataset_row_keys"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("datasets.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    columns_json: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(32), nullable=False)

    dataset: Mapped[DatasetRecord] = relationship(back_populates="row_key_record")
