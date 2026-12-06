"""Explainable quality scoring (ARCHITECTURE.md section 7) (T4.7).

Pure domain logic: no database, HTTP, or IO dependencies.
"""

from __future__ import annotations

from collections import defaultdict

from dq.contracts.enums import Dimension, Severity
from dq.contracts.models import (
    DimensionScore,
    QualityScore,
    RuleResult,
    RuleSpec,
    ScoreContribution,
)

SEVERITY_WEIGHTS: dict[Severity, float] = {
    Severity.CRITICAL: 4.0,
    Severity.HIGH: 3.0,
    Severity.MEDIUM: 2.0,
    Severity.LOW: 1.0,
}


_HEALTHY_THRESHOLD = 90.0
_ATTENTION_THRESHOLD = 70.0


def score_label(overall: float, rules_evaluated: int) -> str:
    """Map an overall score and evaluable rule count to a human label."""
    if rules_evaluated == 0:
        return "Not assessed"
    if overall >= _HEALTHY_THRESHOLD:
        return "Healthy"
    if overall >= _ATTENTION_THRESHOLD:
        return "Needs attention"
    return "At risk"


def score_assessment(
    rules: list[RuleSpec],
    results: list[RuleResult],
    *,
    dimension_weights: dict[Dimension, float] | None = None,
) -> QualityScore:
    """Compute explainable dimension and overall scores with per-rule contributions.

    Rules with ``checked_rows == 0`` or a non-null ``error`` are excluded.
    """
    rule_map = {r.rule_id: r for r in rules}
    grouped: dict[Dimension, list[ScoreContribution]] = defaultdict(list)

    for res in results:
        if res.error is not None or res.checked_rows <= 0:
            continue
        rule = rule_map.get(res.rule_id)
        if rule is None:
            continue
        pass_rate = max(0.0, min(1.0, 1.0 - (res.violations / res.checked_rows)))
        weight = SEVERITY_WEIGHTS.get(rule.severity, 1.0)
        grouped[rule.dimension].append(
            ScoreContribution(
                rule_id=rule.rule_id,
                weight=weight,
                pass_rate=round(pass_rate, 6),
            )
        )

    dim_scores: list[DimensionScore] = []
    weighted_overall_sum = 0.0
    overall_weight_sum = 0.0
    total_evaluable = 0

    for dim in Dimension:
        contribs = grouped.get(dim, [])
        if not contribs:
            dim_scores.append(
                DimensionScore(
                    dimension=dim,
                    score=0.0,
                    rules_evaluated=0,
                    contributions=[],
                )
            )
            continue

        total_evaluable += len(contribs)
        w_sum = sum(c.weight for c in contribs)
        dim_val = 100.0 * sum(c.weight * c.pass_rate for c in contribs) / w_sum
        dim_scores.append(
            DimensionScore(
                dimension=dim,
                score=round(dim_val, 2),
                rules_evaluated=len(contribs),
                contributions=contribs,
            )
        )
        dim_w = (dimension_weights or {}).get(dim, 1.0)
        weighted_overall_sum += dim_w * dim_val
        overall_weight_sum += dim_w

    if total_evaluable == 0 or overall_weight_sum == 0.0:
        return QualityScore(
            overall=0.0,
            label="Not assessed",
            dimensions=dim_scores,
        )

    overall = round(weighted_overall_sum / overall_weight_sum, 2)
    return QualityScore(
        overall=overall,
        label=score_label(overall, total_evaluable),
        dimensions=dim_scores,
    )
