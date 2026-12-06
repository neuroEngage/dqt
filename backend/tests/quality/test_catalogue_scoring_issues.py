"""Unit tests for rule catalogue, scoring, and issue lifecycle (T4.4, T4.7, T4.8)."""

from __future__ import annotations

import polars as pl
import pytest

from dq.contracts.enums import (
    CheckStatus,
    Dimension,
    IssueStatus,
    PredicateOp,
    SemanticType,
    Severity,
)
from dq.contracts.models import (
    ColumnProfile,
    Predicate,
    Relationship,
    RuleResult,
    RuleSpec,
    TableProfile,
)
from dq.quality.domain.ast import validate_predicate
from dq.quality.domain.catalogue import DefaultRuleCatalogue, find_fuzzy_duplicates
from dq.quality.domain.issues import derive_issues, escalate_severity
from dq.quality.domain.scoring import score_assessment


def _rule(
    rule_id: str,
    dim: Dimension,
    sev: Severity = Severity.MEDIUM,
    col: str = "c",
) -> RuleSpec:
    return RuleSpec(
        rule_id=rule_id,
        rule_code=rule_id.upper(),
        name=rule_id,
        dimension=dim,
        columns=[col],
        predicate=Predicate(op=PredicateOp.NOT_NULL, column=col),
        severity=sev,
    )


@pytest.mark.unit
def test_scoring_empty_and_zero_checked_rows() -> None:
    rules = [_rule("r1", Dimension.COMPLETENESS)]
    results = [
        RuleResult(
            rule_id="r1",
            status=CheckStatus.PASSED,
            checked_rows=0,
            violations=0,
            violation_pct=0.0,
        )
    ]
    score = score_assessment(rules, results)
    assert score.overall == 0.0
    assert score.label == "Not assessed"


@pytest.mark.unit
def test_scoring_weights_labels_and_rounding() -> None:
    rules = [
        _rule("r_crit", Dimension.COMPLETENESS, Severity.CRITICAL),
        _rule("r_low", Dimension.COMPLETENESS, Severity.LOW),
        _rule("r_val", Dimension.VALIDITY, Severity.HIGH),
    ]
    results = [
        RuleResult(
            rule_id="r_crit",
            status=CheckStatus.FAILED,
            checked_rows=100,
            violations=10,
            violation_pct=10.0,
        ),
        RuleResult(
            rule_id="r_low",
            status=CheckStatus.PASSED,
            checked_rows=100,
            violations=0,
            violation_pct=0.0,
        ),
        RuleResult(
            rule_id="r_val",
            status=CheckStatus.PASSED,
            checked_rows=100,
            violations=0,
            violation_pct=0.0,
        ),
    ]
    score = score_assessment(rules, results)
    # Completeness: (4*0.9 + 1*1.0) / 5 * 100 = 92.0
    # Validity: 100.0
    # Overall: (92.0 + 100.0) / 2 = 96.0 -> Healthy
    assert score.overall == 96.0
    assert score.label == "Healthy"
    comp = next(d for d in score.dimensions if d.dimension == Dimension.COMPLETENESS)
    assert comp.score == 92.0
    assert len(comp.contributions) == 2

    # Test Needs attention (70..89) and At risk (<70)
    bad_results = [
        RuleResult(
            rule_id="r_crit",
            status=CheckStatus.FAILED,
            checked_rows=100,
            violations=50,
            violation_pct=50.0,
        ),
    ]
    at_risk = score_assessment([rules[0]], bad_results)
    assert at_risk.overall == 50.0
    assert at_risk.label == "At risk"

    needs_attn_res = [
        RuleResult(
            rule_id="r_crit",
            status=CheckStatus.FAILED,
            checked_rows=100,
            violations=20,
            violation_pct=20.0,
        ),
    ]
    needs_attn = score_assessment([rules[0]], needs_attn_res)
    assert needs_attn.overall == 80.0
    assert needs_attn.label == "Needs attention"


@pytest.mark.unit
def test_issue_lifecycle_carryover_autoresolve_and_escalation() -> None:
    r1 = _rule("r1", Dimension.VALIDITY, Severity.MEDIUM, col="email")
    r2 = _rule("r2", Dimension.COMPLETENESS, Severity.HIGH, col="name")

    # Run 1: r1 FAILED with >= 5% -> escalates MEDIUM -> HIGH
    res1 = [
        RuleResult(
            rule_id="r1",
            status=CheckStatus.FAILED,
            checked_rows=100,
            violations=10,
            violation_pct=10.0,
        ),
        RuleResult(
            rule_id="r2",
            status=CheckStatus.WARNING,
            checked_rows=100,
            violations=2,
            violation_pct=2.0,
        ),
    ]
    issues1 = derive_issues(assessment_id="a1", dataset_id="d1", rules=[r1, r2], results=res1)
    assert len(issues1) == 2
    iss_r1 = next(i for i in issues1 if i.rule_id == "r1")
    iss_r2 = next(i for i in issues1 if i.rule_id == "r2")
    assert iss_r1.severity == Severity.HIGH
    assert iss_r2.severity == Severity.HIGH  # not escalated (WARNING < 5%)

    # Mark r1 IN_REVIEW, r2 stays OPEN
    carried = [
        iss_r1.model_copy(update={"status": IssueStatus.IN_REVIEW}),
        iss_r2,
    ]
    # Run 2: r1 still failing (carries IN_REVIEW), r2 hits 0 violations (auto-RESOLVED)
    res2 = [
        RuleResult(
            rule_id="r1",
            status=CheckStatus.FAILED,
            checked_rows=100,
            violations=8,
            violation_pct=8.0,
        ),
        RuleResult(
            rule_id="r2",
            status=CheckStatus.PASSED,
            checked_rows=100,
            violations=0,
            violation_pct=0.0,
        ),
    ]
    issues2 = derive_issues(
        assessment_id="a2",
        dataset_id="d1",
        rules=[r1, r2],
        results=res2,
        previous_issues=carried,
    )
    iss2_r1 = next(i for i in issues2 if i.rule_id == "r1")
    iss2_r2 = next(i for i in issues2 if i.rule_id == "r2")
    assert iss2_r1.status == IssueStatus.IN_REVIEW
    assert iss2_r1.issue_id == iss_r1.issue_id
    assert iss2_r2.status == IssueStatus.RESOLVED
    assert (
        escalate_severity(_rule("c", Dimension.ACCURACY, Severity.CRITICAL), res2[0])
        == Severity.CRITICAL
    )


@pytest.mark.unit
def test_catalogue_rules_for_and_fuzzy_duplicates() -> None:
    profile = TableProfile(
        dataset_id="d1",
        version_id="v1",
        row_count=100,
        columns=[
            ColumnProfile(
                name="customer_id",
                data_type="Int64",
                semantic_type=SemanticType.ID,
                row_count=100,
                null_count=0,
                distinct_count=100,
            ),
            ColumnProfile(
                name="email",
                data_type="String",
                semantic_type=SemanticType.EMAIL,
                row_count=100,
                null_count=2,
                blank_count=1,
                placeholder_count=1,
            ),
            ColumnProfile(
                name="phone",
                data_type="String",
                semantic_type=SemanticType.PHONE,
                row_count=100,
            ),
            ColumnProfile(
                name="amount",
                data_type="Float64",
                semantic_type=SemanticType.CURRENCY,
                row_count=100,
            ),
            ColumnProfile(
                name="created_at",
                data_type="Datetime",
                semantic_type=SemanticType.DATE,
                row_count=100,
            ),
            ColumnProfile(
                name="empty_col",
                data_type="String",
                row_count=100,
                null_count=100,
            ),
        ],
    )
    rels = [
        Relationship(
            from_table="public.orders",
            from_columns=["customer_id"],
            to_table="public.customers",
            to_columns=["id"],
        )
    ]
    catalogue = DefaultRuleCatalogue()
    rules = catalogue.rules_for(profile, rels)
    codes = {r.rule_code for r in rules}
    assert {
        "EMAIL_FORMAT_02",
        "PHONE_FORMAT_01",
        "UNIQUE_ID_01",
        "NOT_NULL_01",
        "NOT_BLANK_01",
        "NOT_PLACEHOLDER_01",
        "ALL_NULL_01",
        "NON_NEGATIVE_01",
        "OUTLIER_IQR_01",
        "NOT_FUTURE_01",
        "WITHIN_AGE_01",
        "NO_DUPLICATE_ROWS_01",
        "FK_EXISTS_01",
    }.issubset(codes)

    col_names = {c.name for c in profile.columns}
    for rule in rules:
        validate_predicate(rule.predicate, available_columns=col_names)

    df = pl.DataFrame({"name": ["Acme Corp", "Acme Corp.", "Totally Different"]})
    dupes = find_fuzzy_duplicates(df, ["name"], threshold=85.0)
    assert len(dupes) == 1
    assert dupes[0]["status"] == "review"
