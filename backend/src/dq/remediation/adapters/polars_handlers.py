"""Polars adapter for executing remediation recipes and building previews."""

from __future__ import annotations

import polars as pl

from dq.contracts.models import DatasetRef, FixPreview, Recipe, RecipeStep, TableProfile
from dq.contracts.ports import DatasetReader
from dq.remediation.domain.handlers import (
    FixHandlerRegistry,
    build_preview,
    default_registry,
    masked_columns_from_profile,
)
from dq.remediation.domain.polars_ops import apply_polars_step, compile_recipe_polars


class PolarsRemediationAdapter:
    """Executes remediation steps and previews on Polars frames via ``DatasetReader``."""

    def __init__(
        self,
        reader: DatasetReader,
        registry: FixHandlerRegistry | None = None,
    ) -> None:
        self._reader = reader
        self._registry = registry or default_registry()

    def apply_recipe(self, frame: pl.LazyFrame, recipe: Recipe) -> pl.LazyFrame:
        """Apply all steps in ``recipe`` to ``frame`` lazily."""
        return compile_recipe_polars(frame, recipe)

    def preview_step(
        self,
        ref: DatasetRef,
        step: RecipeStep,
        *,
        profile: TableProfile | None = None,
        sample_limit: int = 1000,
        preview_limit: int = 20,
        next_version_label: str = "",
        allow_raw_pii: bool = False,
        seed: int = 42,
    ) -> FixPreview:
        """Sample ``ref``, apply ``step`` in Polars, and return a deterministic ``FixPreview``."""
        frame = self._reader.sample(ref, None, sample_limit, seed)
        masked = (
            masked_columns_from_profile(profile, allow_raw_pii=allow_raw_pii)
            if profile is not None
            else set()
        )
        return build_preview(
            frame,
            step,
            key=ref.row_key,
            limit=preview_limit,
            next_version_label=next_version_label,
            masked_columns=masked,
        )


__all__ = [
    "PolarsRemediationAdapter",
    "apply_polars_step",
    "compile_recipe_polars",
]
