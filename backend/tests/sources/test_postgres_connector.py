"""Tests for PostgresConfig, error mapping, catalog types, relationships, and optional @pg."""

from __future__ import annotations

import os
import socket
from urllib.parse import urlparse

import pytest
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as SATimeoutError

from dq.contracts.enums import ErrorCode
from dq.contracts.models import ColumnInfo, Relationship
from dq.sources.adapters.postgres import (
    PoolManager,
    PostgresConfig,
    PostgresConnector,
    map_pg_error,
)
from dq.sources.domain.catalog_types import is_profilable_type, normalize_row_estimate
from dq.sources.domain.host_policy import HostPolicyConfig
from dq.sources.domain.relationships import infer_relationships


class _FakePgError(Exception):
    def __init__(self, msg: str, sqlstate: str | None = None) -> None:
        super().__init__(msg)
        self.sqlstate = sqlstate


@pytest.mark.unit
def test_postgres_config_sslmode_mapping() -> None:
    cfg_default = PostgresConfig(
        connection_id="c1",
        host="db.example.com",
        port=5432,
        database="app",
        username="ro",
        password="p@ss:/?#%ü",
    )
    assert cfg_default.sslmode() == "verify-full"

    cfg_no_verify = PostgresConfig(
        connection_id="c2",
        host="db.example.com",
        port=5432,
        database="app",
        username="ro",
        password="pw",
        require_ssl=True,
        verify_cert=False,
    )
    assert cfg_no_verify.sslmode() == "require"

    cfg_no_ssl = PostgresConfig(
        connection_id="c3",
        host="db.example.com",
        port=5432,
        database="app",
        username="ro",
        password="pw",
        require_ssl=False,
    )
    assert cfg_no_ssl.sslmode() == "disable"


@pytest.mark.unit
def test_pool_manager_special_password_and_pool_reuse() -> None:
    pools = PoolManager()
    try:
        cfg = PostgresConfig(
            connection_id="conn-special",
            host="db.example.com.",
            port=5432,
            database="mydb",
            username="reader",
            password="p@ss:w/ord?#%ü€",
            host_policy=HostPolicyConfig(),
        )
        e1 = pools.get_or_create(cfg, resolver=lambda _h, _p: ["93.184.216.34"])
        e2 = pools.get_or_create(cfg, resolver=lambda _h, _p: ["93.184.216.34"])
        assert e1 is e2
        assert e1.url.password == "p@ss:w/ord?#%ü€"
    finally:
        pools.dispose_all()


@pytest.mark.unit
def test_map_pg_error_variants() -> None:
    assert (
        map_pg_error(_FakePgError("password authentication failed", "28P01")).code
        == ErrorCode.AUTH_FAILED
    )
    assert (
        map_pg_error(_FakePgError("database 'foo' does not exist", "3D000")).code
        == ErrorCode.DATABASE_NOT_FOUND
    )
    assert (
        map_pg_error(_FakePgError("permission denied for database app", "42501")).code
        == ErrorCode.FORBIDDEN
    )
    assert (
        map_pg_error(_FakePgError("canceling statement due to statement timeout", "57014")).code
        == ErrorCode.QUERY_TIMEOUT
    )
    assert map_pg_error(socket.gaierror("name not known")).code == ErrorCode.HOST_UNREACHABLE
    assert map_pg_error(ConnectionRefusedError("refused")).code == ErrorCode.HOST_UNREACHABLE
    assert (
        map_pg_error(SATimeoutError("QueuePool limit of size 3 overflow 2 reached")).code
        == ErrorCode.CONNECTION_TIMEOUT
    )
    assert (
        map_pg_error(OperationalError("SELECT 1", {}, _FakePgError("timeout expired"))).code
        == ErrorCode.CONNECTION_TIMEOUT
    )

    # Distinct SSL error messages
    err_host = map_pg_error(_FakePgError("SSL error: certificate hostname does not match"))
    err_exp = map_pg_error(_FakePgError("SSL error: certificate has expired"))
    err_ca = map_pg_error(_FakePgError("SSL error: certificate verify failed (self-signed)"))
    assert err_host.code == ErrorCode.SSL_CERT_VERIFY_FAILED
    assert err_exp.code == ErrorCode.SSL_CERT_VERIFY_FAILED
    assert err_ca.code == ErrorCode.SSL_CERT_VERIFY_FAILED
    assert len({err_host.message, err_exp.message, err_ca.message}) == 3


@pytest.mark.unit
def test_catalog_types_and_row_estimate() -> None:
    assert normalize_row_estimate(-1) is None
    assert normalize_row_estimate(None) is None
    assert normalize_row_estimate(1234.0) == 1234

    assert is_profilable_type("integer") is True
    assert is_profilable_type("character varying(255)") is True
    assert is_profilable_type("jsonb") is False
    assert is_profilable_type("integer[]") is False
    assert is_profilable_type("geometry") is False
    assert is_profilable_type("status_enum", typtype="e") is False
    assert is_profilable_type("pos_int", typtype="d") is False


@pytest.mark.unit
def test_relationship_inference_and_composite_fks() -> None:
    tables_cols = {
        "public.customers": [
            ColumnInfo(name="id", data_type="bigint", is_pk=True),
            ColumnInfo(name="email", data_type="text"),
        ],
        "sales.orders": [
            ColumnInfo(name="id", data_type="bigint", is_pk=True),
            ColumnInfo(name="customer_id", data_type="integer"),
            ColumnInfo(
                name="parent_order_id", data_type="bigint", is_fk=True, references="sales.orders.id"
            ),
        ],
    }
    declared = [
        Relationship(
            from_table="sales.orders",
            from_columns=["parent_order_id"],
            to_table="sales.orders",
            to_columns=["id"],
            inferred=False,
        )
    ]
    rels = infer_relationships(tables_cols, declared, include_inferred=True)
    assert len(rels) == 2
    assert rels[0].inferred is False
    assert rels[1].inferred is True
    assert rels[1].from_table == "sales.orders"
    assert rels[1].to_table == "public.customers"

    rels_no_infer = infer_relationships(tables_cols, declared, include_inferred=False)
    assert len(rels_no_infer) == 1


@pytest.mark.pg
def test_live_postgres_connector() -> None:
    pg_url = os.environ.get("DQ_TEST_PG_URL")
    if not pg_url:
        pytest.skip("DQ_TEST_PG_URL not set")

    parsed = urlparse(pg_url)
    cfg = PostgresConfig(
        connection_id="live-pg-test",
        host=parsed.hostname or "localhost",
        port=parsed.port or 5432,
        database=(parsed.path or "/postgres").lstrip("/"),
        username=parsed.username or "postgres",
        password=parsed.password or "",
        require_ssl=False,
        host_policy=HostPolicyConfig(
            allow_private_hosts=True, allow_list=("localhost", "127.0.0.1")
        ),
    )
    conn = PostgresConnector(cfg)
    try:
        res = conn.test()
        assert res.ok is True
        schemas = conn.list_schemas()
        assert isinstance(schemas, list)
    finally:
        conn.close()
