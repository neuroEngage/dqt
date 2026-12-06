"""Issue derivation, lifecycle carry-over, severity escalation, and ranking (T4.8).

Pure domain logic: no database, HTTP, or IO dependencies.
"""

from __future__ import annotations

from dq.contracts.enums import CheckStatus, IssueStatus, Severity
from dq.contracts.models import Id, Issue, RuleResult, RuleSpec
from dq.platform.ids import new_id
from dq.quality.domain.scoring import SEVERITY_WEIGHTS

_SEVERITY_ESCALATION: dict[Severity, Severity] = {
    Severity.LOW: Severity.MEDIUM,
    Severity.MEDIUM: Severity.HIGH,
    Severity.HIGH: Severity.CRITICAL,
    Severity.CRITICAL: Severity.CRITICAL,
}

_STATUS_RANK: dict[IssueStatus, int] = {
    IssueStatus.OPEN: 0,
    IssueStatus.IN_REVIEW: 1,
    IssueStatus.ACCEPTED_AS_VALID: 2,
    IssueStatus.RESOLVED: 3,
}


def issue_column_key(rule: RuleSpec) -> str | None:
    """Return the canonical column identifier for issue identity."""
    if not rule.columns:
        return None
    if len(rule.columns) == 1:
        return rule.columns[0]
    return ",".join(rule.columns)


_ESCALATION_THRESHOLD_PCT = 5.0


def escalate_severity(rule: RuleSpec, result: RuleResult) -> Severity:
    """Raise severity by one level when FAILED with ``violation_pct >= 5.0``."""
    if result.status == CheckStatus.FAILED and result.violation_pct >= _ESCALATION_THRESHOLD_PCT:
        return _SEVERITY_ESCALATION[rule.severity]
    return rule.severity


def derive_issues(
    *,
    assessment_id: Id,
    dataset_id: Id,
    rules: list[RuleSpec],
    results: list[RuleResult],
    previous_issues: list[Issue] | None = None,
) -> list[Issue]:
    """Derive ranked issues from rule results, preserving status across runs.

    Identity key is ``(dataset_id, rule_id, column)``.
    - If violations hit 0 and the previous status was not ACCEPTED_AS_VALID, auto-RESOLVED.
    - If violations > 0 and previous status was RESOLVED, re-opens as OPEN.
    - Otherwise carries over previous status (OPEN, IN_REVIEW, ACCEPTED_AS_VALID).
    """
    _ = dataset_id  # part of caller's identity scope for previous_issues
    rule_map = {r.rule_id: r for r in rules}
    prev_map: dict[tuple[str, str | None], Issue] = {
        (iss.rule_id, iss.column): iss for iss in (previous_issues or [])
    }

    derived: list[Issue] = []
    for res in results:
        if res.error is not None:
            continue
        rule = rule_map.get(res.rule_id)
        if rule is None:
            continue
        col = issue_column_key(rule)
        prev = prev_map.get((rule.rule_id, col))

        if res.violations == 0:
            if prev is None:
                continue
            next_status = (
                IssueStatus.ACCEPTED_AS_VALID
                if prev.status == IssueStatus.ACCEPTED_AS_VALID
                else IssueStatus.RESOLVED
            )
            derived.append(
                Issue(
                    issue_id=prev.issue_id,
                    assessment_id=assessment_id,
                    rule_id=rule.rule_id,
                    rule_code=rule.rule_code,
                    column=col,
                    severity=rule.severity,
                    status=next_status,
                    affected_rows=0,
                    summary=f"{rule.name}: 0 violations (resolved)",
                )
            )
            continue

        if prev is not None:
            next_status = IssueStatus.OPEN if prev.status == IssueStatus.RESOLVED else prev.status
            issue_id = prev.issue_id
        else:
            next_status = IssueStatus.OPEN
            issue_id = new_id()

        sev = escalate_severity(rule, res)
        col_label = col or "table"
        summary = (
            f"{rule.name} on '{col_label}': {res.violations} violations ({res.violation_pct:.2f}%)"
        )
        derived.append(
            Issue(
                issue_id=issue_id,
                assessment_id=assessment_id,
                rule_id=rule.rule_id,
                rule_code=rule.rule_code,
                column=col,
                severity=sev,
                status=next_status,
                affected_rows=res.violations,
                summary=summary,
            )
        )

    return rank_issues(derived)


def rank_issues(issues: list[Issue]) -> list[Issue]:
    """Rank issues by status (active first), severity weight desc, affected_rows desc."""
    return sorted(
        issues,
        key=lambda i: (
            _STATUS_RANK.get(i.status, 99),
            -SEVERITY_WEIGHTS.get(i.severity, 0.0),
            -i.affected_rows,
            i.rule_code,
        ),
    )
