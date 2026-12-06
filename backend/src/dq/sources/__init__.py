"""Sources and Catalog module (T2): connections, catalog, SQLGuard, file ingest, and reader."""

from dq.sources.adapters.file_ingest import IngestOptions, IngestResult, ingest_file
from dq.sources.adapters.postgres import (
    PoolManager,
    PostgresConfig,
    PostgresConnector,
    map_pg_error,
)
from dq.sources.adapters.reader import DefaultDatasetReader
from dq.sources.adapters.repo import SourcesRepository
from dq.sources.adapters.vault import FernetSecretVault
from dq.sources.api import build_sources_router
from dq.sources.domain.host_policy import (
    HostPolicyConfig,
    ResolvedHost,
    resolve_and_validate_host,
)
from dq.sources.domain.row_key import (
    RowKeyResolution,
    resolve_row_key,
    validate_row_key_uniqueness,
)
from dq.sources.domain.sql_guard import SQLGuard
from dq.sources.service import (
    ConnectionCreate,
    ConnectionView,
    DatasetView,
    QueryPreviewResult,
    SourcesService,
    UploadView,
)

__all__ = [
    "ConnectionCreate",
    "ConnectionView",
    "DatasetView",
    "DefaultDatasetReader",
    "FernetSecretVault",
    "HostPolicyConfig",
    "IngestOptions",
    "IngestResult",
    "PoolManager",
    "PostgresConfig",
    "PostgresConnector",
    "QueryPreviewResult",
    "ResolvedHost",
    "RowKeyResolution",
    "SQLGuard",
    "SourcesRepository",
    "SourcesService",
    "UploadView",
    "build_sources_router",
    "ingest_file",
    "map_pg_error",
    "resolve_and_validate_host",
    "resolve_row_key",
    "validate_row_key_uniqueness",
]
