"""Profiling module public API."""

from dq.profiling.adapters.pg_profiler import PgProfiler
from dq.profiling.adapters.polars_profiler import PolarsProfiler
from dq.profiling.adapters.repo import (
    InMemoryProfileRepository,
    ProfileRepository,
    ProfileRunRecord,
    SqlAlchemyProfileRepository,
)
from dq.profiling.api import (
    StartProfileRequest,
    StartProfileResponse,
    create_profiling_router,
)
from dq.profiling.domain.disguised_nulls import (
    TextPatternResult,
    count_disguised_nulls,
    detect_text_patterns,
    has_leading_zero_integers,
    is_disguised_null,
)
from dq.profiling.domain.masking import (
    SENSITIVE_SEMANTIC_TYPES,
    apply_privacy_to_top_values,
    mask_email,
    mask_id,
    mask_phone,
    mask_value,
)
from dq.profiling.domain.pg_planner import PostgresProfilePlanner
from dq.profiling.domain.semantic import SEMANTIC_PRECEDENCE, detect_semantic_type
from dq.profiling.domain.stats import (
    DEFAULT_PLACEHOLDERS,
    ColumnDelta,
    ProfileDelta,
    ProfilingConfig,
    compute_histogram,
    compute_percentiles,
    compute_profile_deltas,
    compute_skewness,
    compute_top_k,
)
from dq.profiling.models import ColumnProfileORM, ProfileRunORM
from dq.profiling.service import ProfilingService, make_cache_key

__all__ = [
    "DEFAULT_PLACEHOLDERS",
    "SEMANTIC_PRECEDENCE",
    "SENSITIVE_SEMANTIC_TYPES",
    "ColumnDelta",
    "ColumnProfileORM",
    "InMemoryProfileRepository",
    "PgProfiler",
    "PolarsProfiler",
    "PostgresProfilePlanner",
    "ProfileDelta",
    "ProfileRepository",
    "ProfileRunORM",
    "ProfileRunRecord",
    "ProfilingConfig",
    "ProfilingService",
    "SqlAlchemyProfileRepository",
    "StartProfileRequest",
    "StartProfileResponse",
    "TextPatternResult",
    "apply_privacy_to_top_values",
    "compute_histogram",
    "compute_percentiles",
    "compute_profile_deltas",
    "compute_skewness",
    "compute_top_k",
    "count_disguised_nulls",
    "create_profiling_router",
    "detect_semantic_type",
    "detect_text_patterns",
    "has_leading_zero_integers",
    "is_disguised_null",
    "make_cache_key",
    "mask_email",
    "mask_id",
    "mask_phone",
    "mask_value",
]
