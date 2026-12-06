"""Pure recipe model helpers, canonical JSON, hashing, and step-order validation."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from dq.contracts.models import Recipe, RecipeStep
from dq.platform.errors import validation_error
from dq.platform.hashing import canonical_json, sha256_canonical

MAX_RECIPE_STEPS = 50


def _normalized_step_payload(step: RecipeStep) -> dict[str, object]:
    """Return the semantic payload of a step (excluding ephemeral step_id)."""
    return {
        "fix_type": step.fix_type,
        "column": step.column,
        "params": step.params,
    }


def recipe_canonical_json(steps: Sequence[RecipeStep]) -> str:
    """Return deterministic canonical JSON for a sequence of recipe steps."""
    return canonical_json([_normalized_step_payload(s) for s in steps])


def compute_recipe_hash(steps: Sequence[RecipeStep]) -> str:
    """Compute SHA-256 hex digest of the canonical recipe representation."""
    return sha256_canonical([_normalized_step_payload(s) for s in steps])


def build_recipe(steps: Sequence[RecipeStep]) -> Recipe:
    """Construct a ``Recipe`` with its deterministic ``recipe_hash``.

    Raises ``AppError(VALIDATION_ERROR)`` if the step count exceeds ``MAX_RECIPE_STEPS``.
    """
    step_list = list(steps)
    if len(step_list) > MAX_RECIPE_STEPS:
        raise validation_error(
            f"Recipe exceeds maximum of {MAX_RECIPE_STEPS} steps (got {len(step_list)})",
            {"max_steps": MAX_RECIPE_STEPS, "actual_steps": len(step_list)},
        )
    return Recipe(steps=step_list, recipe_hash=compute_recipe_hash(step_list))


def append_recipes(base: Recipe | None, extra_steps: Sequence[RecipeStep]) -> Recipe:
    """Return a new ``Recipe`` combining ``base.steps`` and ``extra_steps``."""
    base_steps = list(base.steps) if base is not None else []
    return build_recipe([*base_steps, *extra_steps])


def validate_recipe(
    recipe: Recipe,
    columns: Sequence[str],
    *,
    known_fix_types: set[str] | None = None,
    step_validator: Callable[[RecipeStep, list[str]], list[str]] | None = None,
) -> list[str]:
    """Validate that all steps in ``recipe`` compile in order against ``columns``.

    Checks:
    - Step count <= ``MAX_RECIPE_STEPS`` (50).
    - ``fix_type`` is known (when ``known_fix_types`` is provided).
    - ``step.column`` and any column lists in ``step.params`` (``columns``, ``subset``)
      exist in the schema at the exact point the step executes.
    - Optional ``step_validator`` hook for handler-specific parameter checks.

    Returns the resulting ordered list of column names.
    """
    if len(recipe.steps) > MAX_RECIPE_STEPS:
        raise validation_error(
            f"Recipe exceeds maximum of {MAX_RECIPE_STEPS} steps (got {len(recipe.steps)})",
            {"max_steps": MAX_RECIPE_STEPS, "actual_steps": len(recipe.steps)},
        )

    current_cols = list(columns)
    col_set = set(current_cols)

    for idx, step in enumerate(recipe.steps):
        if known_fix_types is not None and step.fix_type not in known_fix_types:
            raise validation_error(
                f"Unknown fix_type {step.fix_type!r} at step {idx}",
                {"step_index": idx, "fix_type": step.fix_type},
            )
        if step.column is not None and step.column not in col_set:
            raise validation_error(
                f"Column {step.column!r} does not exist at step {idx} ({step.fix_type})",
                {"step_index": idx, "column": step.column, "available_columns": current_cols},
            )
        for param_key in ("columns", "subset"):
            param_cols = step.params.get(param_key)
            if isinstance(param_cols, list):
                for col_name in param_cols:
                    if not isinstance(col_name, str) or col_name not in col_set:
                        raise validation_error(
                            f"Column {col_name!r} in '{param_key}' does not exist at step {idx}",
                            {
                                "step_index": idx,
                                "param": param_key,
                                "column": col_name,
                                "available_columns": current_cols,
                            },
                        )
        if step_validator is not None:
            current_cols = step_validator(step, current_cols)
            col_set = set(current_cols)

    return current_cols
