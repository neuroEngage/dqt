"""Tests for SourcesService, SourcesRepository, DefaultDatasetReader, RowKey, and FastAPI router."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import polars as pl
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import SecretStr

from dq.contracts.enums import Environment, ErrorCode, Role, SourceKind
from dq.contracts.models import ColumnInfo, DatasetRef, Principal
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError
from dq.sources.adapters.reader import DefaultDatasetReader
from dq.sources.adapters.repo import SourcesRepository
from dq.sources.adapters.vault import FernetSecretVault
from dq.sources.api import build_sources_router
from dq.sources.domain.row_key import resolve_row_key, validate_row_key_uniqueness
from dq.sources.domain.sql_guard import SQLGuard
from dq.sources.service import ConnectionCreate, SourcesService
from dq.testing.fakes import FakeAuditLog, FakeAuthorizer, FakeClock, FakeSourceConnector


def _make_service(
    tmp_path: Path,
    *,
    fake_connector: FakeSourceConnector | None = None,
) -> tuple[SourcesService, FakeAuditLog]:
    db_path = tmp_path / "meta.db"
    engine = create_metadata_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    session = factory()
    repo = SourcesRepository(session)
    key = Fernet.generate_key().decode("ascii")
    vault = FernetSecretVault([key])
    audit = FakeAuditLog()
    conn_to_use = fake_connector or FakeSourceConnector()
    svc = SourcesService(
        repo=repo,
        vault=vault,
        authorizer=FakeAuthorizer(),
        audit=audit,
        clock=FakeClock(datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)),
        data_dir=tmp_path,
        connector_factory=lambda _rec, _pw: conn_to_use,
    )
    return svc, audit


@pytest.mark.unit
def test_connections_crud_test_secrets_and_workspace_isolation(tmp_path: Path) -> None:
    fake_conn = FakeSourceConnector(has_write_privileges=True)
    svc, audit = _make_service(tmp_path, fake_connector=fake_conn)

    mgr = Principal(
        user_id="u1", email="mgr@x.com", workspace_id="ws1", roles=[Role.SOURCE_MANAGER]
    )
    other_ws = Principal(
        user_id="u2", email="o@x.com", workspace_id="ws2", roles=[Role.ADMIN], is_admin=True
    )

    created = svc.create_connection(
        mgr,
        ConnectionCreate(
            name="prod-pg",
            host="db.example.com",
            database="app",
            username="ro_user",
            password=SecretStr("super-secret-pw"),
            block_write_privileges=True,
        ),
    )
    # Secrets never appear in returned DTO or audit events
    assert "super-secret-pw" not in created.model_dump_json()
    assert all("super-secret-pw" not in str(ev.detail) for ev in audit.events)

    # Workspace isolation answers 404 NOT_FOUND
    with pytest.raises(AppError) as exc_ws:
        svc.get_connection(other_ws, created.id)
    assert exc_ws.value.code == ErrorCode.NOT_FOUND

    # Write privilege policy blocks test() when block_write_privileges=True
    test_res = svc.test_connection(mgr, created.id)
    assert test_res.ok is False
    assert test_res.error_code == ErrorCode.SOURCE_NOT_READ_ONLY.value

    svc.delete_connection(mgr, created.id)
    with pytest.raises(AppError) as exc_del:
        svc.get_connection(mgr, created.id)
    assert exc_del.value.code == ErrorCode.NOT_FOUND


@pytest.mark.unit
def test_catalog_paging_search_sort_1000_columns_and_relationships(tmp_path: Path) -> None:
    # Build a 1,050-column table + a second table for paging/search/sort
    wide_cols = {f"c_{i}": [i] for i in range(1050)}
    wide_df = pl.DataFrame(wide_cols)
    orders_df = pl.DataFrame({"id": [1, 2, 3], "customer_id": [10, 20, 30]})
    customers_df = pl.DataFrame({"id": [10, 20]})

    cols_meta = {
        "public.customers": [ColumnInfo(name="id", data_type="bigint", is_pk=True)],
        "sales.orders": [
            ColumnInfo(name="id", data_type="bigint", is_pk=True),
            ColumnInfo(name="customer_id", data_type="bigint"),
        ],
    }
    fake_conn = FakeSourceConnector(
        tables={
            "public.customers": customers_df,
            "sales.orders": orders_df,
            "analytics.wide_tbl": wide_df,
        },
        columns_meta=cols_meta,
    )
    svc, _ = _make_service(tmp_path, fake_connector=fake_conn)
    mgr = Principal(
        user_id="u1", email="mgr@x.com", workspace_id="ws1", roles=[Role.SOURCE_MANAGER]
    )
    conn = svc.create_connection(
        mgr, ConnectionCreate(name="pg", host="db.example.com", database="app")
    )

    reflected = svc.refresh_catalog(mgr, conn.id, include_inferred_relationships=True)
    assert reflected == 3

    # Paging, schema filter, search, sort by rows
    page1 = svc.list_catalog_tables(mgr, conn.id, sort="rows", offset=0, limit=2)
    assert page1.total == 3
    assert len(page1.items) == 2
    assert page1.items[0].name == "orders"

    filtered = svc.list_catalog_tables(mgr, conn.id, schema="analytics", search="wide")
    assert filtered.total == 1
    assert filtered.items[0].column_count == 1050

    wide_cols_out = svc.get_catalog_columns(mgr, conn.id, "analytics", "wide_tbl")
    assert len(wide_cols_out) == 1050

    rels = svc.list_relationships(mgr, conn.id, include_inferred=True)
    assert len(rels) == 1
    assert rels[0].inferred is True
    assert rels[0].from_table == "sales.orders"
    assert rels[0].to_table == "public.customers"


@pytest.mark.unit
def test_upload_dedup_dataset_register_row_key_and_reader(tmp_path: Path) -> None:
    svc, _ = _make_service(tmp_path)
    mgr = Principal(
        user_id="u1", email="mgr@x.com", workspace_id="ws1", roles=[Role.SOURCE_MANAGER]
    )

    csv_bytes = b"id,email\n1,a@b.com\n1,a@b.com\n2,\n"
    up1 = svc.upload_file(mgr, filename="users.csv", chunks=[csv_bytes])
    assert up1.reused is False

    # Identical re-upload -> reuse
    up2 = svc.upload_file(mgr, filename="users.csv", chunks=[csv_bytes], on_duplicate="reuse")
    assert up2.id == up1.id
    assert up2.reused is True

    # Identical re-upload -> error
    with pytest.raises(AppError) as exc_dup:
        svc.upload_file(mgr, filename="users.csv", chunks=[csv_bytes], on_duplicate="error")
    assert exc_dup.value.code == ErrorCode.CONFLICT

    ds = svc.register_dataset(
        mgr,
        name="users_ds",
        source_id=up1.id,
        kind=SourceKind.FILE,
        relation="",
        upload_id=up1.id,
    )
    assert ds.row_key == []
    assert ds.warnings

    # Set row key on sample with duplicates -> warns
    updated = svc.set_row_key(mgr, ds.id, ["id"])
    assert updated.row_key == ["id"]
    assert any("not unique" in w.lower() for w in updated.warnings)

    # DatasetReader scan & sample
    ref = svc.get_dataset(mgr, ds.id)
    reader = DefaultDatasetReader()
    lf = reader.scan(ref)
    assert lf.collect().height == 3
    sampled = reader.sample(ref, ["id"], limit=2, seed=42)
    assert sampled.height == 2
    assert sampled.columns == ["id"]


@pytest.mark.unit
def test_row_key_resolution_priority_and_uniqueness() -> None:
    cols_pk = [
        ColumnInfo(name="id", data_type="int", is_pk=True, nullable=False),
        ColumnInfo(name="email", data_type="text", is_unique=True, nullable=False),
    ]
    assert resolve_row_key(cols_pk).source == "primary_key"

    cols_uq = [
        ColumnInfo(name="id", data_type="int", nullable=True),
        ColumnInfo(name="email", data_type="text", is_unique=True, nullable=False),
    ]
    res_uq = resolve_row_key(cols_uq)
    assert res_uq.source == "unique_index"
    assert res_uq.columns == ["email"]

    df_nulls = pl.DataFrame({"id": [1, None, 2]})
    warnings = validate_row_key_uniqueness(df_nulls, ["id"])
    assert any("NULL" in w for w in warnings)


@pytest.mark.unit
def test_dataset_reader_postgresql_uses_tablesample() -> None:
    customers_df = pl.DataFrame({"id": [1, 2, 3, 4], "name": ["a", "b", "c", "d"]})
    fake_conn = FakeSourceConnector(tables={"public.customers": customers_df})
    reader = DefaultDatasetReader(connector_lookup=lambda _sid: fake_conn)

    ref = DatasetRef(
        dataset_id="d1",
        version_id="v1",
        source_id="s1",
        kind=SourceKind.POSTGRESQL,
        relation="public.customers",
        environment=Environment.DEVELOPMENT,
    )
    sampled = reader.sample(ref, ["id"], limit=2, seed=42)
    assert sampled.height <= 2
    assert sampled.columns == ["id"]


@pytest.mark.unit
def test_api_router_endpoints_and_query_preview(tmp_path: Path) -> None:
    customers_df = pl.DataFrame({"id": [1, 2, 3], "name": ["Alice", "Bob", "Carol"]})
    fake_conn = FakeSourceConnector(tables={"public.customers": customers_df})
    svc, _ = _make_service(tmp_path, fake_connector=fake_conn)
    analyst = Principal(
        user_id="u1",
        email="a@x.com",
        workspace_id="ws1",
        roles=[Role.SOURCE_MANAGER, Role.ANALYST],
    )

    app = FastAPI()

    @app.exception_handler(AppError)
    def _app_err(_req: object, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict())

    app.include_router(build_sources_router(lambda: svc, lambda: analyst))
    client = TestClient(app)

    resp = client.post(
        "/sources/connections",
        json={"name": "main-pg", "host": "db.example.com", "database": "app"},
    )
    assert resp.status_code == 200
    conn_id = resp.json()["id"]

    # Guarded query preview
    q_ok = client.post(
        f"/sources/connections/{conn_id}/query",
        json={"sql": SQLGuard().validate('SELECT id, name FROM "public"."customers"'), "limit": 2},
    )
    assert q_ok.status_code == 200
    assert q_ok.json()["row_count"] == 2
