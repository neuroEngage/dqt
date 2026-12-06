"""Unit tests for T5.1 Recipe model, canonical hashing, validation, and flat SQL compilation."""

from __future__ import annotations

import pytest
from sqlglot import exp

from dq.contracts.enums import ErrorCode
from dq.contracts.models import RecipeStep
from dq.platform.errors import AppError
from dq.remediation.domain.recipe import (
    MAX_RECIPE_STEPS,
    append_recipes,
    build_recipe,
    compute_recipe_hash,
    recipe_canonical_json,
    validate_recipe,
)
from dq.remediation.domain.sql_handlers import compile_recipe_sql


@pytest.mark.unit
def test_recipe_hash_identical_across_key_order_and_step_ids() -> None:
    s1 = RecipeStep(
        step_id="id-1",
        fix_type="impute_numeric",
        column="amount",
        params={"strategy": "median", "resolved_value": 42.0, "cast_policy": "float"},
    )
    s2 = RecipeStep(
        step_id="different-id-99",
        fix_type="impute_numeric",
        column="amount",
        params={"cast_policy": "float", "resolved_value": 42, "strategy": "median"},
    )
    assert recipe_canonical_json([s1]) == recipe_canonical_json([s2])
    assert compute_recipe_hash([s1]) == compute_recipe_hash([s2])


@pytest.mark.unit
def test_max_50_steps_enforced() -> None:
    steps = [
        RecipeStep(step_id=f"s{i}", fix_type="trim", column="name") for i in range(MAX_RECIPE_STEPS)
    ]
    recipe = build_recipe(steps)
    assert len(recipe.steps) == MAX_RECIPE_STEPS

    too_many = [*steps, RecipeStep(step_id="s51", fix_type="trim", column="name")]
    with pytest.raises(AppError) as exc_info:
        build_recipe(too_many)
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_validate_recipe_checks_columns_and_fix_types() -> None:
    recipe = build_recipe(
        [
            RecipeStep(step_id="1", fix_type="trim", column="name"),
            RecipeStep(step_id="2", fix_type="dedupe", params={"subset": ["missing_col"]}),
        ]
    )
    with pytest.raises(AppError) as exc_info:
        validate_recipe(recipe, ["name", "age"], known_fix_types={"trim", "dedupe"})
    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR

    bad_col = build_recipe([RecipeStep(step_id="1", fix_type="trim", column="ghost")])
    with pytest.raises(AppError) as exc_info2:
        validate_recipe(bad_col, ["name"], known_fix_types={"trim"})
    assert exc_info2.value.code == ErrorCode.VALIDATION_ERROR

    bad_ft = build_recipe([RecipeStep(step_id="1", fix_type="no_such_fix", column="name")])
    with pytest.raises(AppError) as exc_info3:
        validate_recipe(bad_ft, ["name"], known_fix_types={"trim"})
    assert exc_info3.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_append_recipes_cumulative() -> None:
    r1 = build_recipe([RecipeStep(step_id="1", fix_type="trim", column="name")])
    r2 = append_recipes(
        r1,
        [RecipeStep(step_id="2", fix_type="change_case", column="name", params={"case": "lower"})],
    )
    assert len(r2.steps) == 2
    assert r2.recipe_hash != r1.recipe_hash


@pytest.mark.unit
def test_long_recipe_chain_compiles_flat_sql() -> None:
    steps = [
        RecipeStep(step_id=f"s{i}", fix_type="trim" if i % 2 == 0 else "change_case", column="name")
        for i in range(45)
    ]
    steps.append(RecipeStep(step_id="s45", fix_type="drop_null_rows", column="name"))
    recipe = build_recipe(steps)
    sel = compile_recipe_sql(recipe, exp.table_("users"), ["id", "name"])
    sql = sel.sql("duckdb")
    # Flat compilation: only a single SELECT, no nested subqueries
    assert sql.upper().count("SELECT ") == 1
    assert "FROM users" in sql or 'FROM "users"' in sql
