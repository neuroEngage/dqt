"""FastAPI application factory mounting all module routers under ``/api/v1`` (T8.1)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, cast

from cryptography.fernet import Fernet
from fastapi import APIRouter, Depends, FastAPI
from fastapi.routing import APIRoute
from pydantic import BaseModel, SecretStr

from dq.api.auth import get_authorizer, get_identity_provider, require, require_principal
from dq.api.middleware import SlidingWindowRateLimiter, configure_middleware
from dq.api.wiring import build_container
from dq.contracts.models import DatasetRef, Id, Principal
from dq.identity import api as identity_api
from dq.identity import router as identity_router
from dq.insights import create_insights_router
from dq.jobs import create_jobs_router
from dq.platform.config import Settings, load_settings
from dq.profiling import create_profiling_router
from dq.quality import api as quality_api
from dq.quality import router as quality_router
from dq.remediation import api as remediation_api
from dq.remediation.api import router as remediation_router
from dq.sources import SourcesService, build_sources_router


class HealthResponse(BaseModel):
    """Health check response payload."""

    status: str


def _stable_operation_id(route: APIRoute) -> str:
    """Generate deterministic OpenAPI operationId values across runs."""
    tag = str(route.tags[0]) if route.tags else "api"
    return f"{tag}_{route.name}"


def _default_fake_settings() -> Settings:
    """Return in-memory/SQLite development settings when ``use_fakes=True``."""
    return Settings(
        metadata_db_url=SecretStr("sqlite:///:memory:"),
        secret_keys=SecretStr(Fernet.generate_key().decode("ascii")),
    )


def create_app(
    settings: Settings | None = None,
    *,
    use_fakes: bool = False,
    rate_limiter: SlidingWindowRateLimiter | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application.

    Args:
        settings: Explicit application settings. When ``None`` and ``use_fakes=False``,
            settings are loaded from environment variables via ``load_settings()``.
        use_fakes: When ``True``, wires in-memory/SQLite fakes for isolated testing.
        rate_limiter: Optional rate limiter instance (useful for deterministic tests).
    """
    resolved_settings = settings or (_default_fake_settings() if use_fakes else load_settings())
    container = build_container(resolved_settings, use_fakes=use_fakes)

    app = FastAPI(
        title="Data Quality Workbench API",
        version="0.1.0",
        debug=False,
        generate_unique_id_function=_stable_operation_id,
    )

    limiter = configure_middleware(app, resolved_settings, rate_limiter=rate_limiter)
    app.state.container = container
    app.state.rate_limiter = limiter

    @app.get(
        "/health",
        response_model=HealthResponse,
        tags=["system"],
        operation_id="health_check",
    )
    def health() -> HealthResponse:
        """Liveness probe endpoint (unauthenticated)."""
        return HealthResponse(status="ok")

    @app.head("/health", include_in_schema=False, operation_id="health_check_head")
    def health_head() -> None:
        """HEAD liveness probe endpoint (unauthenticated)."""
        return None

    principal_dep = cast(Callable[[], Principal], require_principal)
    sources_svc_dep = cast(Callable[[], SourcesService], container.get_sources_service)

    api_v1 = APIRouter(prefix="/api/v1")
    api_v1.include_router(identity_router)
    api_v1.include_router(
        build_sources_router(
            get_service=sources_svc_dep,
            get_principal=principal_dep,
        )
    )
    api_v1.include_router(
        create_profiling_router(
            get_service=container.get_profiling_service,
            get_principal=principal_dep,
        )
    )
    api_v1.include_router(quality_router)
    api_v1.include_router(remediation_router)
    api_v1.include_router(
        create_insights_router(
            get_service=container.get_insights_service,
            get_principal=require_principal,
            require_permission=require,
        )
    )
    api_v1.include_router(
        create_jobs_router(
            get_service=container.get_job_service,
            get_principal=principal_dep,
            get_authorizer=container.get_authorizer,
        )
    )
    app.include_router(api_v1)

    def _dataset_ref_resolver_dep(
        principal: Annotated[Principal, Depends(require_principal)],
    ) -> Callable[[Id, Id | None], DatasetRef]:
        return lambda dataset_id, version_id: container.resolve_dataset_ref(
            principal, dataset_id, version_id
        )

    app.dependency_overrides[get_identity_provider] = container.get_identity_provider
    app.dependency_overrides[get_authorizer] = container.get_authorizer
    app.dependency_overrides[identity_api.get_identity_provider] = container.get_identity_provider
    app.dependency_overrides[identity_api.get_identity_service] = container.get_identity_service
    app.dependency_overrides[quality_api.get_quality_service] = container.get_quality_service
    app.dependency_overrides[quality_api.get_current_principal] = require_principal
    app.dependency_overrides[quality_api.get_dataset_ref_resolver] = _dataset_ref_resolver_dep
    app.dependency_overrides[remediation_api.get_remediation_service] = (
        container.get_remediation_service
    )
    app.dependency_overrides[remediation_api.get_current_principal] = require_principal

    return app


__all__ = ["HealthResponse", "create_app"]
