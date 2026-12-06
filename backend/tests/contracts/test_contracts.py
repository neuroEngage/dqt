"""Contract tests: imports, JSON round-trip, and immutability."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from dq.contracts import (
    CONTRACTS_VERSION,
    AuditEvent,
    CheckStatus,
    ColumnProfile,
    DatasetRef,
    Dimension,
    Environment,
    ErrorCode,
    FixPlan,
    FixState,
    Predicate,
    PredicateOp,
    Principal,
    Recipe,
    RecipeStep,
    Role,
    RuleResult,
    RuleSpec,
    Severity,
    SourceKind,
    TableProfile,
)


@pytest.mark.unit
def test_contracts_version_and_dto_roundtrip() -> None:
    assert CONTRACTS_VERSION == 1

    principal = Principal(
        user_id="u1",
        email="alice@example.com",
        workspace_id="w1",
        roles=[Role.ANALYST],
    )
    assert Principal.model_validate_json(principal.model_dump_json()) == principal

    pred = Predicate(
        op=PredicateOp.AND,
        children=[
            Predicate(op=PredicateOp.NOT_NULL, column="email"),
            Predicate(op=PredicateOp.MATCHES_REGEX, column="email", args={"pattern": r"^.+@.+$"}),
        ],
    )
    rule = RuleSpec(
        rule_id="r1",
        rule_code="EMAIL_FORMAT_02",
        name="Valid email",
        dimension=Dimension.VALIDITY,
        columns=["email"],
        predicate=pred,
        severity=Severity.HIGH,
    )
    assert RuleSpec.model_validate_json(rule.model_dump_json()) == rule

    ref = DatasetRef(
        dataset_id="d1",
        version_id="v1",
        source_id="s1",
        kind=SourceKind.FILE,
        relation="/tmp/customers.parquet",
        recipe=Recipe(
            steps=[RecipeStep(step_id="st1", fix_type="trim", column="name", params={})],
            recipe_hash="abc",
        ),
        row_key=["id"],
        environment=Environment.DEVELOPMENT,
    )
    assert DatasetRef.model_validate_json(ref.model_dump_json()) == ref

    col_prof = ColumnProfile(name="email", data_type="Utf8", row_count=100, null_count=5)
    assert col_prof.null_pct == 5.0
    tbl_prof = TableProfile(
        dataset_id="d1",
        version_id="v1",
        row_count=100,
        columns=[col_prof],
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    dumped = tbl_prof.model_dump_json(exclude={"columns": {"__all__": {"null_pct"}}})
    assert TableProfile.model_validate_json(dumped) == tbl_prof

    ev = AuditEvent(
        event_id="e1",
        at=datetime(2026, 1, 1, tzinfo=UTC),
        actor_id="u1",
        workspace_id="w1",
        action="fix.approved",
        target_type="fix_plan",
        target_id="fp1",
    )
    assert AuditEvent.model_validate_json(ev.model_dump_json()) == ev

    plan = FixPlan(
        plan_id="fp1",
        dataset_id="d1",
        base_version_id="v1",
        recipe=Recipe(),
        state=FixState.DRAFT,
        requested_by="u1",
    )
    assert FixPlan.model_validate_json(plan.model_dump_json()) == plan

    res = RuleResult(
        rule_id="r1",
        status=CheckStatus.PASSED,
        checked_rows=100,
        violations=0,
        violation_pct=0.0,
    )
    assert RuleResult.model_validate_json(res.model_dump_json()) == res
    assert ErrorCode.VALIDATION_ERROR.value == "VALIDATION_ERROR"


@pytest.mark.unit
def test_dtos_are_frozen_and_forbid_extra() -> None:
    principal = Principal(user_id="u1", email="a@b.com")
    with pytest.raises(ValidationError):
        principal.user_id = "u2"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        Principal(user_id="u1", email="a@b.com", unknown="x")  # type: ignore[call-arg]
