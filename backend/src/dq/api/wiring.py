"""Dependency-injection wiring composing module services and adapters (T8.1)."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from dq.api.auth import resolve_workspace
from dq.contracts.enums import Environment, ErrorCode, SourceKind
from dq.contracts.models import DatasetRef, Id, Principal, SamplingPolicy
from dq.contracts.ports import (
    AuditLog,
    Authorizer,
    Clock,
    DatasetReader,
    JobRunner,
    ProgressReporter,
    SecretVault,
)
from dq.identity import (
    DefaultAuthorizer,
    IdentityProvider,
    IdentityRepository,
    IdentityService,
    LocalIdentityProvider,
    SqlAuditLog,
)
from dq.insights import InMemoryInsightsRepo, InsightsService, SqlAlchemyInsightsRepo
from dq.jobs import (
    InlineJobRunner,
    InMemoryConcurrencyLimiter,
    InMemoryJobRepository,
    JobService,
    SqlJobRepository,
)
from dq.platform.clock import SystemClock
from dq.platform.config import Settings
from dq.platform.db import Base, create_metadata_engine, create_session_factory, session_scope
from dq.platform.errors import AppError
from dq.profiling import (
    InMemoryProfileRepository,
    PolarsProfiler,
    ProfilingConfig,
    ProfilingService,
    SqlAlchemyProfileRepository,
)
from dq.quality import (
    DefaultRuleCatalogue,
    InMemoryQualityRepository,
    PolarsEngine,
    QualityService,
    SqlQualityRepository,
)
from dq.remediation import (
    InMemoryRemediationRepo,
    RemediationService,
    SqlRemediationRepo,
)
from dq.sources import (
    DefaultDatasetReader,
    FernetSecretVault,
    HostPolicyConfig,
    SourcesRepository,
    SourcesService,
)
from dq.sources.service import DatasetView
from dq.testing.fakes import FakeAuthorizer, FakeSecretVault


@dataclass
class AppContainer:
    """Composition root holding wired services, repositories, and ports."""

    settings: Settings
    use_fakes: bool
    engine: Engine
    session_factory: sessionmaker[Session]
    clock: Clock
    vault: SecretVault
    authorizer: Authorizer
    audit_log: AuditLog
    reader: DatasetReader
    identity_provider: IdentityProvider
    identity_service: IdentityService
    job_service: JobService
    job_runner: JobRunner
    profiling_service: ProfilingService
    quality_service: QualityService
    remediation_service: RemediationService
    insights_service: InsightsService

    def get_identity_provider(self) -> IdentityProvider:
        return self.identity_provider

    def get_identity_service(self) -> IdentityService:
        return self.identity_service

    def get_authorizer(self) -> Authorizer:
        return self.authorizer

    def _on_dataset_registered(self, principal: Principal, view: object) -> None:
        if isinstance(view, DatasetView):
            self.remediation_service.register_initial_version(
                principal,
                dataset_id=view.id,
                source_id=view.source_id,
                kind=view.kind,
                relation=view.relation,
                row_key=view.row_key,
                environment=view.environment,
                version_id=view.current_version_id,
            )

    def get_sources_service(self) -> Iterator[SourcesService]:
        """Yield a per-request transactional SourcesService."""
        with session_scope(self.session_factory) as session:
            yield SourcesService(
                repo=SourcesRepository(session),
                vault=self.vault,
                authorizer=self.authorizer,
                audit=self.audit_log,
                clock=self.clock,
                data_dir=self.settings.data_dir,
                host_policy=HostPolicyConfig(allow_private_hosts=self.settings.allow_private_hosts),
                max_upload_mb=self.settings.max_upload_mb,
                max_excel_upload_mb=self.settings.max_excel_upload_mb,
                max_query_rows=self.settings.max_query_rows,
                query_timeout_s=self.settings.query_timeout_s,
                on_dataset_registered=self._on_dataset_registered,
            )

    def get_profiling_service(self) -> ProfilingService:
        return self.profiling_service

    def get_quality_service(self) -> QualityService:
        return self.quality_service

    def get_remediation_service(self) -> RemediationService:
        return self.remediation_service

    def get_insights_service(self) -> InsightsService:
        return self.insights_service

    def get_job_service(self) -> JobService:
        return self.job_service

    def resolve_dataset_ref(
        self,
        principal: Principal,
        dataset_id: Id,
        version_id: Id | None = None,
    ) -> DatasetRef:
        """Resolve ``(dataset_id, version_id)`` in ``principal``'s active workspace."""
        ws_id = resolve_workspace(principal)
        try:
            return self.remediation_service.resolve_ref(principal, dataset_id, version_id)
        except AppError as exc:
            if exc.code != ErrorCode.NOT_FOUND:
                raise
        with session_scope(self.session_factory) as session:
            repo = SourcesRepository(session)
            rec = repo.get_dataset(ws_id, dataset_id)
            rk = repo.get_dataset_row_key(rec.id)
            return DatasetRef(
                dataset_id=rec.id,
                version_id=version_id or rec.current_version_id,
                source_id=rec.source_id,
                kind=SourceKind(rec.kind),
                relation=rec.relation,
                row_key=rk,
                environment=Environment(rec.environment),
            )


def build_container(settings: Settings, *, use_fakes: bool = False) -> AppContainer:
    """Build an ``AppContainer`` with real adapters or in-memory/SQLite fakes."""
    clock: Clock = SystemClock()

    if use_fakes:
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
            future=True,
        )
        Base.metadata.create_all(engine)
        vault: SecretVault = FakeSecretVault()
        authorizer: Authorizer = FakeAuthorizer()
    else:
        db_url = settings.metadata_db_url.get_secret_value()
        engine = create_metadata_engine(db_url)
        if db_url.startswith("sqlite"):
            Base.metadata.create_all(engine)
        vault = FernetSecretVault(settings.parsed_secret_keys())
        authorizer = DefaultAuthorizer()

    session_factory = create_session_factory(engine)
    audit_log: AuditLog = SqlAuditLog(session_factory)
    reader: DatasetReader = DefaultDatasetReader(query_timeout_s=settings.query_timeout_s)

    identity_repo = IdentityRepository(session_factory)
    identity_provider = LocalIdentityProvider(
        identity_repo,
        clock,
        audit_log=audit_log,
        session_ttl=timedelta(minutes=settings.session_ttl_minutes),
    )
    identity_service = IdentityService(
        identity_repo,
        identity_provider,
        authorizer,
        audit_log,
        clock,
    )

    job_repo = InMemoryJobRepository() if use_fakes else SqlJobRepository(session_factory)
    job_service = JobService(
        repo=job_repo,
        limiter=InMemoryConcurrencyLimiter(),
        clock=clock,
    )
    job_runner: JobRunner = InlineJobRunner(job_service)

    profile_repo = (
        InMemoryProfileRepository() if use_fakes else SqlAlchemyProfileRepository(session_factory)
    )
    polars_profiler = PolarsProfiler(reader, clock=clock)
    profiling_service = ProfilingService(
        profile_repo,
        {SourceKind.FILE: polars_profiler, SourceKind.POSTGRESQL: polars_profiler},
        authorizer,
        clock=clock,
        job_runner=job_runner,
    )

    def _run_profile_job(payload: dict[str, object], progress: ProgressReporter) -> str:
        ws_id = str(payload["workspace_id"])
        sys_principal = Principal(
            user_id="system",
            email="system@internal",
            workspace_id=ws_id,
            is_admin=True,
        )
        ref = DatasetRef.model_validate(payload["ref"])
        sampling = SamplingPolicy.model_validate(payload.get("sampling") or {})
        cfg = ProfilingConfig.model_validate(payload.get("config") or {})
        cols = payload.get("columns")
        col_list = list(cols) if isinstance(cols, list) else None
        run = profiling_service.run_profile(
            sys_principal,
            ref,
            columns=col_list,
            sampling=sampling,
            config=cfg,
            force=bool(payload.get("force", False)),
            progress=progress,
        )
        return run.run_id

    if isinstance(job_runner, InlineJobRunner):
        job_runner.register_handler("profile_dataset", _run_profile_job)

    quality_repo = (
        InMemoryQualityRepository() if use_fakes else SqlQualityRepository(session_factory)
    )
    quality_service = QualityService(
        repo=quality_repo,
        authorizer=authorizer,
        audit_log=audit_log,
        default_engine=PolarsEngine(reader, clock=clock),
        catalogue=DefaultRuleCatalogue(),
        clock=clock,
    )

    remediation_repo = (
        InMemoryRemediationRepo() if use_fakes else SqlRemediationRepo(session_factory)
    )
    remediation_service = RemediationService(
        repo=remediation_repo,
        reader=reader,
        authorizer=authorizer,
        audit_log=audit_log,
        clock=clock,
    )

    insights_repo = InMemoryInsightsRepo() if use_fakes else SqlAlchemyInsightsRepo(session_factory)
    insights_service = InsightsService(
        repo=insights_repo,
        authorizer=authorizer,
        audit_log=audit_log,
        clock=clock,
    )

    return AppContainer(
        settings=settings,
        use_fakes=use_fakes,
        engine=engine,
        session_factory=session_factory,
        clock=clock,
        vault=vault,
        authorizer=authorizer,
        audit_log=audit_log,
        reader=reader,
        identity_provider=identity_provider,
        identity_service=identity_service,
        job_service=job_service,
        job_runner=job_runner,
        profiling_service=profiling_service,
        quality_service=quality_service,
        remediation_service=remediation_service,
        insights_service=insights_service,
    )


__all__ = ["AppContainer", "build_container"]
