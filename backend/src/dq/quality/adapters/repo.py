"""Repository port and SQLAlchemy / in-memory implementations for quality."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from dq.contracts.enums import CheckStatus, Dimension, IssueStatus, Severity
from dq.contracts.models import (
    Assessment,
    Id,
    Issue,
    Predicate,
    QualityScore,
    RuleResult,
    RuleSpec,
)
from dq.platform.hashing import sha256_text
from dq.quality.models import (
    AcceptedValueRecord,
    AssessmentRecord,
    IssueDispositionRecord,
    IssueRecord,
    RuleRecord,
    RuleResultRecord,
)


@runtime_checkable
class QualityRepository(Protocol):
    """Persistence port for rules, assessments, issues, and accepted values."""

    def save_rule(
        self,
        workspace_id: Id,
        rule: RuleSpec,
        *,
        dataset_id: Id | None = None,
        version: int = 1,
    ) -> tuple[RuleSpec, int]: ...

    def get_rule(self, workspace_id: Id, rule_id: Id) -> tuple[RuleSpec, int] | None: ...

    def list_rules(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        enabled_only: bool = False,
    ) -> list[RuleSpec]: ...

    def delete_rule(self, workspace_id: Id, rule_id: Id) -> bool: ...

    def save_assessment(self, workspace_id: Id, assessment: Assessment) -> Assessment: ...

    def get_assessment(self, workspace_id: Id, assessment_id: Id) -> Assessment | None: ...

    def get_latest_assessment(self, workspace_id: Id, dataset_id: Id) -> Assessment | None: ...

    def save_issues(self, workspace_id: Id, dataset_id: Id, issues: list[Issue]) -> None: ...

    def list_issues(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        status: IssueStatus | None = None,
    ) -> list[Issue]: ...

    def get_issue(self, workspace_id: Id, issue_id: Id) -> Issue | None: ...

    def update_issue_status(
        self,
        workspace_id: Id,
        issue_id: Id,
        status: IssueStatus,
        *,
        reason: str,
        actor_id: Id,
    ) -> Issue | None: ...

    def add_accepted_value(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
        value: str,
        *,
        reason: str,
        actor_id: Id,
    ) -> str: ...

    def get_accepted_values(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
    ) -> set[str]: ...


class InMemoryQualityRepository:
    """In-memory ``QualityRepository`` for fast unit tests and fake wiring."""

    def __init__(self) -> None:
        # (workspace_id, rule_id) -> (RuleSpec, dataset_id, version)
        self._rules: dict[tuple[str, str], tuple[RuleSpec, str | None, int]] = {}
        # (workspace_id, assessment_id) -> Assessment
        self._assessments: dict[tuple[str, str], Assessment] = {}
        # (workspace_id, issue_id) -> (dataset_id, Issue)
        self._issues: dict[tuple[str, str], tuple[str, Issue]] = {}
        self._dispositions: list[dict[str, str]] = []
        # (workspace_id, dataset_id, rule_id, column) -> set[str]
        self._accepted: dict[tuple[str, str, str, str], set[str]] = {}

    def save_rule(
        self,
        workspace_id: Id,
        rule: RuleSpec,
        *,
        dataset_id: Id | None = None,
        version: int = 1,
    ) -> tuple[RuleSpec, int]:
        self._rules[(workspace_id, rule.rule_id)] = (rule, dataset_id, version)
        return rule, version

    def get_rule(self, workspace_id: Id, rule_id: Id) -> tuple[RuleSpec, int] | None:
        item = self._rules.get((workspace_id, rule_id))
        if item is None:
            return None
        return item[0], item[2]

    def list_rules(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        enabled_only: bool = False,
    ) -> list[RuleSpec]:
        out: list[RuleSpec] = []
        for (ws, _), (rule, ds_id, _) in self._rules.items():
            if ws != workspace_id:
                continue
            if dataset_id is not None and ds_id not in (None, dataset_id):
                continue
            if enabled_only and not rule.enabled:
                continue
            out.append(rule)
        return out

    def delete_rule(self, workspace_id: Id, rule_id: Id) -> bool:
        return self._rules.pop((workspace_id, rule_id), None) is not None

    def save_assessment(self, workspace_id: Id, assessment: Assessment) -> Assessment:
        self._assessments[(workspace_id, assessment.assessment_id)] = assessment
        return assessment

    def get_assessment(self, workspace_id: Id, assessment_id: Id) -> Assessment | None:
        return self._assessments.get((workspace_id, assessment_id))

    def get_latest_assessment(self, workspace_id: Id, dataset_id: Id) -> Assessment | None:
        matches = [
            a
            for (ws, _), a in self._assessments.items()
            if ws == workspace_id and a.dataset_id == dataset_id
        ]
        if not matches:
            return None
        return matches[-1]

    def save_issues(self, workspace_id: Id, dataset_id: Id, issues: list[Issue]) -> None:
        for iss in issues:
            self._issues[(workspace_id, iss.issue_id)] = (dataset_id, iss)

    def list_issues(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        status: IssueStatus | None = None,
    ) -> list[Issue]:
        out: list[Issue] = []
        for (ws, _), (ds_id, iss) in self._issues.items():
            if ws != workspace_id:
                continue
            if dataset_id is not None and ds_id != dataset_id:
                continue
            if status is not None and iss.status != status:
                continue
            out.append(iss)
        return out

    def get_issue(self, workspace_id: Id, issue_id: Id) -> Issue | None:
        item = self._issues.get((workspace_id, issue_id))
        return item[1] if item is not None else None

    def update_issue_status(
        self,
        workspace_id: Id,
        issue_id: Id,
        status: IssueStatus,
        *,
        reason: str,
        actor_id: Id,
    ) -> Issue | None:
        item = self._issues.get((workspace_id, issue_id))
        if item is None:
            return None
        ds_id, iss = item
        updated = iss.model_copy(update={"status": status})
        self._issues[(workspace_id, issue_id)] = (ds_id, updated)
        self._dispositions.append(
            {
                "workspace_id": workspace_id,
                "issue_id": issue_id,
                "status": status.value,
                "reason": reason,
                "actor_id": actor_id,
            }
        )
        return updated

    def add_accepted_value(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
        value: str,
        *,
        reason: str,
        actor_id: Id,
    ) -> str:
        _ = (reason, actor_id)
        key = (workspace_id, dataset_id, rule_id, column)
        self._accepted.setdefault(key, set()).add(value)
        return sha256_text(value)

    def get_accepted_values(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
    ) -> set[str]:
        return set(self._accepted.get((workspace_id, dataset_id, rule_id, column), set()))


class SqlQualityRepository:
    """SQLAlchemy-backed ``QualityRepository``."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    @staticmethod
    def _to_rule_spec(rec: RuleRecord) -> RuleSpec:
        return RuleSpec(
            rule_id=rec.rule_id,
            rule_code=rec.rule_code,
            name=rec.name,
            dimension=Dimension(rec.dimension),
            columns=list(rec.columns_json),
            predicate=Predicate.model_validate(rec.predicate_json),
            severity=Severity(rec.severity),
            warn_pct=rec.warn_pct,
            fail_pct=rec.fail_pct,
            enabled=rec.enabled,
            builtin=rec.builtin,
            description=rec.description,
        )

    def save_rule(
        self,
        workspace_id: Id,
        rule: RuleSpec,
        *,
        dataset_id: Id | None = None,
        version: int = 1,
    ) -> tuple[RuleSpec, int]:
        with self._factory() as session:
            existing = session.scalar(
                select(RuleRecord).where(
                    RuleRecord.workspace_id == workspace_id,
                    RuleRecord.rule_id == rule.rule_id,
                )
            )
            if existing is None:
                rec = RuleRecord(
                    rule_id=rule.rule_id,
                    workspace_id=workspace_id,
                    dataset_id=dataset_id,
                    rule_code=rule.rule_code,
                    name=rule.name,
                    dimension=rule.dimension.value,
                    columns_json=list(rule.columns),
                    predicate_json=rule.predicate.model_dump(mode="json"),
                    severity=rule.severity.value,
                    warn_pct=rule.warn_pct,
                    fail_pct=rule.fail_pct,
                    enabled=rule.enabled,
                    builtin=rule.builtin,
                    version=version,
                    description=rule.description,
                )
                session.add(rec)
            else:
                existing.rule_code = rule.rule_code
                existing.name = rule.name
                existing.dimension = rule.dimension.value
                existing.columns_json = list(rule.columns)
                existing.predicate_json = rule.predicate.model_dump(mode="json")
                existing.severity = rule.severity.value
                existing.warn_pct = rule.warn_pct
                existing.fail_pct = rule.fail_pct
                existing.enabled = rule.enabled
                existing.description = rule.description
                existing.version = version
            session.commit()
            return rule, version

    def get_rule(self, workspace_id: Id, rule_id: Id) -> tuple[RuleSpec, int] | None:
        with self._factory() as session:
            rec = session.scalar(
                select(RuleRecord).where(
                    RuleRecord.workspace_id == workspace_id,
                    RuleRecord.rule_id == rule_id,
                )
            )
            if rec is None:
                return None
            return self._to_rule_spec(rec), rec.version

    def list_rules(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        enabled_only: bool = False,
    ) -> list[RuleSpec]:
        with self._factory() as session:
            stmt = select(RuleRecord).where(RuleRecord.workspace_id == workspace_id)
            if enabled_only:
                stmt = stmt.where(RuleRecord.enabled.is_(True))
            recs = list(session.scalars(stmt).all())
            out: list[RuleSpec] = []
            for rec in recs:
                if dataset_id is not None and rec.dataset_id not in (None, dataset_id):
                    continue
                out.append(self._to_rule_spec(rec))
            return out

    def delete_rule(self, workspace_id: Id, rule_id: Id) -> bool:
        with self._factory() as session:
            rec = session.scalar(
                select(RuleRecord).where(
                    RuleRecord.workspace_id == workspace_id,
                    RuleRecord.rule_id == rule_id,
                )
            )
            if rec is None:
                return False
            session.delete(rec)
            session.commit()
            return True

    def save_assessment(self, workspace_id: Id, assessment: Assessment) -> Assessment:
        if assessment.created_at is None:
            raise RuntimeError("Assessment created_at must be set before persistence")
        with self._factory() as session:
            rec = AssessmentRecord(
                assessment_id=assessment.assessment_id,
                workspace_id=workspace_id,
                dataset_id=assessment.dataset_id,
                version_id=assessment.version_id,
                overall_score=assessment.score.overall,
                score_label=assessment.score.label,
                score_json=assessment.score.model_dump(mode="json"),
                assessed_at=assessment.created_at,
            )
            session.add(rec)
            for rr in assessment.results:
                session.add(
                    RuleResultRecord(
                        assessment_id=assessment.assessment_id,
                        rule_id=rr.rule_id,
                        status=rr.status.value,
                        checked_rows=rr.checked_rows,
                        violations=rr.violations,
                        violation_pct=rr.violation_pct,
                        is_estimated=rr.is_estimated,
                        failing_keys_json=rr.failing_keys_sample,
                        error=rr.error,
                    )
                )
            session.commit()
            return assessment

    def _hydrate_assessment(self, session: Session, rec: AssessmentRecord) -> Assessment:
        res_recs = list(
            session.scalars(
                select(RuleResultRecord).where(RuleResultRecord.assessment_id == rec.assessment_id)
            ).all()
        )
        results = [
            RuleResult(
                rule_id=r.rule_id,
                status=CheckStatus(r.status),
                checked_rows=r.checked_rows,
                violations=r.violations,
                violation_pct=r.violation_pct,
                is_estimated=r.is_estimated,
                failing_keys_sample=list(r.failing_keys_json),
                error=r.error,
            )
            for r in res_recs
        ]
        return Assessment(
            assessment_id=rec.assessment_id,
            dataset_id=rec.dataset_id,
            version_id=rec.version_id,
            results=results,
            score=QualityScore.model_validate(rec.score_json),
            created_at=rec.assessed_at,
        )

    def get_assessment(self, workspace_id: Id, assessment_id: Id) -> Assessment | None:
        with self._factory() as session:
            rec = session.scalar(
                select(AssessmentRecord).where(
                    AssessmentRecord.workspace_id == workspace_id,
                    AssessmentRecord.assessment_id == assessment_id,
                )
            )
            if rec is None:
                return None
            return self._hydrate_assessment(session, rec)

    def get_latest_assessment(self, workspace_id: Id, dataset_id: Id) -> Assessment | None:
        with self._factory() as session:
            rec = session.scalar(
                select(AssessmentRecord)
                .where(
                    AssessmentRecord.workspace_id == workspace_id,
                    AssessmentRecord.dataset_id == dataset_id,
                )
                .order_by(AssessmentRecord.assessed_at.desc())
                .limit(1)
            )
            if rec is None:
                return None
            return self._hydrate_assessment(session, rec)

    def save_issues(self, workspace_id: Id, dataset_id: Id, issues: list[Issue]) -> None:
        with self._factory() as session:
            for iss in issues:
                existing = session.scalar(
                    select(IssueRecord).where(
                        IssueRecord.workspace_id == workspace_id,
                        IssueRecord.issue_id == iss.issue_id,
                    )
                )
                if existing is None:
                    session.add(
                        IssueRecord(
                            issue_id=iss.issue_id,
                            workspace_id=workspace_id,
                            dataset_id=dataset_id,
                            assessment_id=iss.assessment_id,
                            rule_id=iss.rule_id,
                            rule_code=iss.rule_code,
                            column=iss.column,
                            severity=iss.severity.value,
                            status=iss.status.value,
                            affected_rows=iss.affected_rows,
                            summary=iss.summary,
                        )
                    )
                else:
                    existing.assessment_id = iss.assessment_id
                    existing.severity = iss.severity.value
                    existing.status = iss.status.value
                    existing.affected_rows = iss.affected_rows
                    existing.summary = iss.summary
            session.commit()

    def list_issues(
        self,
        workspace_id: Id,
        *,
        dataset_id: Id | None = None,
        status: IssueStatus | None = None,
    ) -> list[Issue]:
        with self._factory() as session:
            stmt = select(IssueRecord).where(IssueRecord.workspace_id == workspace_id)
            if dataset_id is not None:
                stmt = stmt.where(IssueRecord.dataset_id == dataset_id)
            if status is not None:
                stmt = stmt.where(IssueRecord.status == status.value)
            recs = list(session.scalars(stmt).all())
            return [
                Issue(
                    issue_id=r.issue_id,
                    assessment_id=r.assessment_id,
                    rule_id=r.rule_id,
                    rule_code=r.rule_code,
                    column=r.column,
                    severity=Severity(r.severity),
                    status=IssueStatus(r.status),
                    affected_rows=r.affected_rows,
                    summary=r.summary,
                )
                for r in recs
            ]

    def get_issue(self, workspace_id: Id, issue_id: Id) -> Issue | None:
        with self._factory() as session:
            r = session.scalar(
                select(IssueRecord).where(
                    IssueRecord.workspace_id == workspace_id,
                    IssueRecord.issue_id == issue_id,
                )
            )
            if r is None:
                return None
            return Issue(
                issue_id=r.issue_id,
                assessment_id=r.assessment_id,
                rule_id=r.rule_id,
                rule_code=r.rule_code,
                column=r.column,
                severity=Severity(r.severity),
                status=IssueStatus(r.status),
                affected_rows=r.affected_rows,
                summary=r.summary,
            )

    def update_issue_status(
        self,
        workspace_id: Id,
        issue_id: Id,
        status: IssueStatus,
        *,
        reason: str,
        actor_id: Id,
    ) -> Issue | None:
        with self._factory() as session:
            r = session.scalar(
                select(IssueRecord).where(
                    IssueRecord.workspace_id == workspace_id,
                    IssueRecord.issue_id == issue_id,
                )
            )
            if r is None:
                return None
            r.status = status.value
            session.add(
                IssueDispositionRecord(
                    workspace_id=workspace_id,
                    issue_id=issue_id,
                    status=status.value,
                    reason=reason,
                    actor_id=actor_id,
                )
            )
            session.commit()
            return Issue(
                issue_id=r.issue_id,
                assessment_id=r.assessment_id,
                rule_id=r.rule_id,
                rule_code=r.rule_code,
                column=r.column,
                severity=Severity(r.severity),
                status=IssueStatus(r.status),
                affected_rows=r.affected_rows,
                summary=r.summary,
            )

    def add_accepted_value(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
        value: str,
        *,
        reason: str,
        actor_id: Id,
    ) -> str:
        val_hash = sha256_text(value)
        with self._factory() as session:
            existing = session.scalar(
                select(AcceptedValueRecord).where(
                    AcceptedValueRecord.workspace_id == workspace_id,
                    AcceptedValueRecord.dataset_id == dataset_id,
                    AcceptedValueRecord.rule_id == rule_id,
                    AcceptedValueRecord.column == column,
                    AcceptedValueRecord.value_hash == val_hash,
                )
            )
            if existing is None:
                session.add(
                    AcceptedValueRecord(
                        workspace_id=workspace_id,
                        dataset_id=dataset_id,
                        rule_id=rule_id,
                        column=column,
                        value_hash=val_hash,
                        raw_value=value,
                        reason=reason,
                        actor_id=actor_id,
                    )
                )
                session.commit()
        return val_hash

    def get_accepted_values(
        self,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
    ) -> set[str]:
        with self._factory() as session:
            recs = list(
                session.scalars(
                    select(AcceptedValueRecord).where(
                        AcceptedValueRecord.workspace_id == workspace_id,
                        AcceptedValueRecord.dataset_id == dataset_id,
                        AcceptedValueRecord.rule_id == rule_id,
                        AcceptedValueRecord.column == column,
                    )
                ).all()
            )
            return {r.raw_value for r in recs}
