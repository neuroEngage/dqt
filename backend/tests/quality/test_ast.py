"""Unit tests for Rule AST validation and safe regex checks (T4.1)."""

from __future__ import annotations

import pytest

from dq.contracts.enums import ErrorCode, PredicateOp
from dq.contracts.models import Predicate
from dq.platform.errors import AppError
from dq.quality.domain.ast import (
    MAX_DEPTH,
    MAX_NODES,
    MAX_REGEX_LEN,
    predicate_from_dict,
    referenced_columns,
    validate_predicate,
    validate_regex_pattern,
)


@pytest.mark.unit
def test_ast_valid_nested_predicate() -> None:
    pred = Predicate(
        op=PredicateOp.AND,
        children=[
            Predicate(op=PredicateOp.NOT_NULL, column="email"),
            Predicate(
                op=PredicateOp.MATCHES_REGEX,
                column="email",
                args={"pattern": r"^[^@]+@[^@]+\.[^@]+$", "case_insensitive": True},
            ),
        ],
    )
    validate_predicate(pred, available_columns={"email", "id"})
    assert referenced_columns(pred) == {"email"}


@pytest.mark.unit
def test_ast_depth_bomb_rejected() -> None:
    node = Predicate(op=PredicateOp.NOT_NULL, column="a")
    for _ in range(MAX_DEPTH):
        node = Predicate(op=PredicateOp.NOT, children=[node])
    # Depth is now MAX_DEPTH + 1 (6)
    with pytest.raises(AppError) as exc:
        validate_predicate(node, available_columns={"a"})
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_ast_node_count_bomb_rejected() -> None:
    children = [Predicate(op=PredicateOp.NOT_NULL, column="a") for _ in range(MAX_NODES)]
    pred = Predicate(op=PredicateOp.AND, children=children)  # 31 nodes total
    with pytest.raises(AppError) as exc:
        validate_predicate(pred, available_columns={"a"})
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_ast_unknown_column_rejected() -> None:
    pred = Predicate(op=PredicateOp.COLUMN_ORDER, column="start_at", args={"other": "missing"})
    with pytest.raises(AppError) as exc:
        validate_predicate(pred, available_columns={"start_at"})
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
@pytest.mark.parametrize(
    "bad_pattern",
    [
        "",
        "a" * (MAX_REGEX_LEN + 1),
        "(a+)+",
        "(a*)*",
        "([a-z]+)*",
        "(?=foo)bar",
        "(?!foo)bar",
        r"(a)\1",
        "(?i)abc",
        "a++",
        "[unclosed",
    ],
)
def test_ast_unsafe_or_invalid_regex_rejected(bad_pattern: str) -> None:
    with pytest.raises(AppError) as exc:
        validate_regex_pattern(bad_pattern)
    assert exc.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_ast_arg_schema_validation() -> None:
    bad_cases = [
        Predicate(op=PredicateOp.BETWEEN, column="x", args={"min": 10, "max": 5}),
        Predicate(op=PredicateOp.BETWEEN, column="x", args={}),
        Predicate(op=PredicateOp.LENGTH_BETWEEN, column="x", args={"min": -1}),
        Predicate(op=PredicateOp.IN_SET, column="x", args={"values": []}),
        Predicate(op=PredicateOp.WITHIN_AGE, column="x", args={"max_days": 0}),
        Predicate(op=PredicateOp.NOT_FUTURE, column="x", args={"grace_seconds": -5}),
        Predicate(op=PredicateOp.NOT_OUTLIER_IQR, column="x", args={"k": 0}),
        Predicate(op=PredicateOp.NOT_OUTLIER_ZSCORE, column="x", args={"threshold": -1}),
        Predicate(
            op=PredicateOp.FK_EXISTS,
            column="a",
            args={"ref_table": "other", "ref_columns": ["id", "extra"]},
        ),
        Predicate(op=PredicateOp.NOT, children=[]),
        Predicate(
            op=PredicateOp.AND,
            column="x",
            children=[Predicate(op=PredicateOp.NOT_NULL, column="x")],
        ),
    ]
    for pred in bad_cases:
        with pytest.raises(AppError) as exc:
            validate_predicate(pred, available_columns={"x", "a"})
        assert exc.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.unit
def test_predicate_from_dict_rejects_malformed() -> None:
    with pytest.raises(AppError) as exc:
        predicate_from_dict({"op": "not_an_op"})
    assert exc.value.code == ErrorCode.VALIDATION_ERROR
