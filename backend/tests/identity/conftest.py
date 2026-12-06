"""Shared fixtures for identity tests (SQLite in-memory, no external DB)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from dq.identity.adapters.repo import IdentityRepository, SqlAuditLog
from dq.identity.api import get_identity_provider, get_identity_service, router
from dq.identity.authorizer import DefaultAuthorizer
from dq.identity.models import (  # noqa: F401 - register ORM tables on Base.metadata
    AuditEventORM,
    MembershipORM,
    SessionORM,
    UserORM,
    WorkspaceORM,
)
from dq.identity.providers import LocalIdentityProvider
from dq.identity.service import IdentityService
from dq.platform.clock import FixedClock
from dq.platform.db import Base, create_session_factory
from dq.platform.errors import AppError


@pytest.fixture()
def engine() -> Iterator[Engine]:
    eng = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )

    @event.listens_for(eng, "connect")
    def _set_fk(dbapi_conn: object, _conn_record: object) -> None:
        cursor = dbapi_conn.cursor()  # type: ignore[attr-defined]
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(eng)
    yield eng
    Base.metadata.drop_all(eng)
    eng.dispose()


@pytest.fixture()
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(engine)


@pytest.fixture()
def clock() -> FixedClock:
    return FixedClock()


@pytest.fixture()
def repo(session_factory: sessionmaker[Session]) -> IdentityRepository:
    return IdentityRepository(session_factory)


@pytest.fixture()
def audit_log(session_factory: sessionmaker[Session]) -> SqlAuditLog:
    return SqlAuditLog(session_factory)


@pytest.fixture()
def authorizer() -> DefaultAuthorizer:
    return DefaultAuthorizer()


@pytest.fixture()
def provider(
    repo: IdentityRepository,
    clock: FixedClock,
    audit_log: SqlAuditLog,
) -> LocalIdentityProvider:
    return LocalIdentityProvider(
        repo,
        clock,
        audit_log=audit_log,
        session_ttl=timedelta(hours=2),
        max_failed_attempts=3,
        lockout_duration=timedelta(minutes=10),
    )


@pytest.fixture()
def service(
    repo: IdentityRepository,
    provider: LocalIdentityProvider,
    authorizer: DefaultAuthorizer,
    audit_log: SqlAuditLog,
    clock: FixedClock,
) -> IdentityService:
    return IdentityService(repo, provider, authorizer, audit_log, clock)


@pytest.fixture()
def client(
    service: IdentityService,
    provider: LocalIdentityProvider,
) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_identity_service] = lambda: service
    app.dependency_overrides[get_identity_provider] = lambda: provider

    @app.exception_handler(AppError)
    def _app_error_handler(_request: Request, exc: AppError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content=exc.to_dict(request_id="test-req"))

    return TestClient(app, base_url="https://testserver")
