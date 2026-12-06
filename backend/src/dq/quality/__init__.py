"""Public API for the quality module."""

from dq.quality.adapters.polars_engine import PolarsEngine
from dq.quality.adapters.postgres_engine import PostgresEngine
from dq.quality.adapters.repo import (
    InMemoryQualityRepository,
    QualityRepository,
    SqlQualityRepository,
)
from dq.quality.api import router
from dq.quality.domain.ast import (
    MAX_DEPTH,
    MAX_NODES,
    MAX_REGEX_LEN,
    REMEDIATION_SAFE_LABEL,
    predicate_from_dict,
    referenced_columns,
    validate_predicate,
    validate_regex_pattern,
)
from dq.quality.domain.catalogue import DefaultRuleCatalogue, find_fuzzy_duplicates
from dq.quality.domain.issues import derive_issues, escalate_severity, rank_issues
from dq.quality.domain.scoring import score_assessment, score_label
from dq.quality.domain.sql_compiler import (
    build_affected_rows_sql,
    build_evaluation_sql,
    compile_reason_expr,
    compile_valid_expr,
)
from dq.quality.service import QualityService

__all__ = [
    "MAX_DEPTH",
    "MAX_NODES",
    "MAX_REGEX_LEN",
    "REMEDIATION_SAFE_LABEL",
    "DefaultRuleCatalogue",
    "InMemoryQualityRepository",
    "PolarsEngine",
    "PostgresEngine",
    "QualityRepository",
    "QualityService",
    "SqlQualityRepository",
    "build_affected_rows_sql",
    "build_evaluation_sql",
    "compile_reason_expr",
    "compile_valid_expr",
    "derive_issues",
    "escalate_severity",
    "find_fuzzy_duplicates",
    "predicate_from_dict",
    "rank_issues",
    "referenced_columns",
    "router",
    "score_assessment",
    "score_label",
    "validate_predicate",
    "validate_regex_pattern",
]
