"""Remediation and versioning module (T5): FixHandlers, recipes, versions, FixPlans, export."""

from dq.remediation.adapters.export import (
    DisabledSandboxWriter,
    ExportResult,
    SandboxWriter,
    export_version,
)
from dq.remediation.adapters.polars_handlers import (
    PolarsRemediationAdapter,
    apply_polars_step,
    compile_recipe_polars,
)
from dq.remediation.adapters.repo import (
    DatasetVersionRecord,
    InMemoryRemediationRepo,
    RemediationRepository,
    SqlRemediationRepo,
)
from dq.remediation.domain.handlers import (
    BaseFixHandler,
    FixHandlerRegistry,
    HandlerMetadata,
    build_preview,
    default_registry,
)
from dq.remediation.domain.recipe import (
    MAX_RECIPE_STEPS,
    append_recipes,
    build_recipe,
    compute_recipe_hash,
    recipe_canonical_json,
    validate_recipe,
)
from dq.remediation.domain.sql_handlers import compile_recipe_sql, step_to_select
from dq.remediation.service import RemediationService

__all__ = [
    "MAX_RECIPE_STEPS",
    "BaseFixHandler",
    "DatasetVersionRecord",
    "DisabledSandboxWriter",
    "ExportResult",
    "FixHandlerRegistry",
    "HandlerMetadata",
    "InMemoryRemediationRepo",
    "PolarsRemediationAdapter",
    "RemediationRepository",
    "RemediationService",
    "SandboxWriter",
    "SqlRemediationRepo",
    "append_recipes",
    "apply_polars_step",
    "build_preview",
    "build_recipe",
    "compile_recipe_polars",
    "compile_recipe_sql",
    "compute_recipe_hash",
    "default_registry",
    "export_version",
    "recipe_canonical_json",
    "step_to_select",
    "validate_recipe",
]
