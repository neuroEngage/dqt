"""Quality service: custom rules, bounded-parallel assessment, issues, and investigate."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Literal

from dq.contracts.enums import CheckStatus, Dimension, ErrorCode, IssueStatus, Permission, Severity
from dq.contracts.models import (
    AffectedRow,
    Assessment,
    AuditEvent,
    DatasetRef,
    Id,
    Issue,
    Page,
    Principal,
    Relationship,
    RuleResult,
    RuleSpec,
    TableProfile,
)
from dq.contracts.ports import (
    AuditLog,
    Authorizer,
    Clock,
    PredicateEngine,
    ProgressReporter,
    RuleCatalogue,
)
from dq.platform.clock import SystemClock
from dq.platform.errors import AppError, not_found, validation_error
from dq.platform.ids import new_id
from dq.quality.adapters.repo import QualityRepository
from dq.quality.domain.ast import predicate_from_dict, referenced_columns, validate_predicate
from dq.quality.domain.catalogue import DefaultRuleCatalogue
from dq.quality.domain.issues import derive_issues, issue_column_key, rank_issues
from dq.quality.domain.scoring import score_assessment

DEFAULT_EXPORT_CAP = 100_000
MAX_PAGE_LIMIT = 200


class QualityService:
    """Orchestrates rule management, assessment execution, issue lifecycle, and investigate."""

    def __init__(
        self,
        *,
        repo: QualityRepository,
        authorizer: Authorizer,
        audit_log: AuditLog,
        default_engine: PredicateEngine,
        catalogue: RuleCatalogue | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._repo = repo
        self._authorizer = authorizer
        self._audit = audit_log
        self._default_engine = default_engine
        self._catalogue = catalogue or DefaultRuleCatalogue()
        self._clock = clock or SystemClock()

    def _check_workspace(self, principal: Principal, workspace_id: Id) -> None:
        if (
            not principal.is_admin
            and principal.workspace_id is not None
            and principal.workspace_id != workspace_id
        ):
            raise not_found("workspace", workspace_id)

    def _audit_event(
        self,
        *,
        principal: Principal,
        workspace_id: Id,
        action: str,
        target_type: str,
        target_id: Id | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self._audit.record(
            AuditEvent(
                event_id=new_id(),
                at=self._clock.now(),
                actor_id=principal.user_id,
                workspace_id=workspace_id,
                action=action,
                target_type=target_type,
                target_id=target_id,
                detail=detail or {},
            )
        )

    # ------------------------------------------------------------------ rules
    def create_custom_rule(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        rule_code: str,
        name: str,
        dimension: Dimension,
        predicate_data: dict[str, Any],
        dataset_id: Id | None = None,
        severity: Severity = Severity.MEDIUM,
        warn_pct: float = 0.1,
        fail_pct: float = 1.0,
        description: str = "",
        available_columns: list[str] | set[str] | None = None,
    ) -> tuple[RuleSpec, int]:
        """Validate structured JSON into a ``Predicate`` and save a versioned custom rule."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ASSESS_RUN)

        predicate = predicate_from_dict(predicate_data)
        validate_predicate(predicate, available_columns=available_columns)
        cols = sorted(referenced_columns(predicate))
        rule = RuleSpec(
            rule_id=new_id(),
            rule_code=rule_code,
            name=name,
            dimension=dimension,
            columns=cols,
            predicate=predicate,
            severity=severity,
            warn_pct=warn_pct,
            fail_pct=fail_pct,
            enabled=True,
            builtin=False,
            description=description,
        )
        saved, version = self._repo.save_rule(workspace_id, rule, dataset_id=dataset_id, version=1)
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="rule.created",
            target_type="rule",
            target_id=saved.rule_id,
            detail={"rule_code": saved.rule_code, "version": version},
        )
        return saved, version

    def update_custom_rule(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        rule_id: Id,
        name: str | None = None,
        predicate_data: dict[str, Any] | None = None,
        severity: Severity | None = None,
        warn_pct: float | None = None,
        fail_pct: float | None = None,
        description: str | None = None,
        available_columns: list[str] | set[str] | None = None,
    ) -> tuple[RuleSpec, int]:
        """Update a custom rule and increment its version."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ASSESS_RUN)

        existing = self._repo.get_rule(workspace_id, rule_id)
        if existing is None:
            raise not_found("rule", rule_id)
        current, current_version = existing

        updates: dict[str, Any] = {}
        if name is not None:
            updates["name"] = name
        if severity is not None:
            updates["severity"] = severity
        if warn_pct is not None:
            updates["warn_pct"] = warn_pct
        if fail_pct is not None:
            updates["fail_pct"] = fail_pct
        if description is not None:
            updates["description"] = description
        if predicate_data is not None:
            pred = predicate_from_dict(predicate_data)
            validate_predicate(pred, available_columns=available_columns)
            updates["predicate"] = pred
            updates["columns"] = sorted(referenced_columns(pred))

        updated_rule = current.model_copy(update=updates)
        saved, next_ver = self._repo.save_rule(
            workspace_id, updated_rule, version=current_version + 1
        )
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="rule.updated",
            target_type="rule",
            target_id=saved.rule_id,
            detail={"version": next_ver},
        )
        return saved, next_ver

    def set_rule_enabled(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        rule_id: Id,
        enabled: bool,
    ) -> RuleSpec:
        """Enable or disable a rule."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ASSESS_RUN)

        existing = self._repo.get_rule(workspace_id, rule_id)
        if existing is None:
            raise not_found("rule", rule_id)
        current, current_version = existing
        updated = current.model_copy(update={"enabled": enabled})
        saved, _ = self._repo.save_rule(workspace_id, updated, version=current_version)
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="rule.toggled",
            target_type="rule",
            target_id=saved.rule_id,
            detail={"enabled": enabled},
        )
        return saved

    def get_rule(self, principal: Principal, *, workspace_id: Id, rule_id: Id) -> RuleSpec:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        existing = self._repo.get_rule(workspace_id, rule_id)
        if existing is None:
            raise not_found("rule", rule_id)
        return existing[0]

    def list_rules(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        dataset_id: Id | None = None,
        enabled_only: bool = False,
    ) -> list[RuleSpec]:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        return self._repo.list_rules(workspace_id, dataset_id=dataset_id, enabled_only=enabled_only)

    def delete_rule(self, principal: Principal, *, workspace_id: Id, rule_id: Id) -> None:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ASSESS_RUN)
        if not self._repo.delete_rule(workspace_id, rule_id):
            raise not_found("rule", rule_id)
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="rule.deleted",
            target_type="rule",
            target_id=rule_id,
        )

    # ------------------------------------------------------------ assessments
    def assess(  # noqa: PLR0915
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        ref: DatasetRef,
        rules: list[RuleSpec] | None = None,
        profile: TableProfile | None = None,
        relationships: list[Relationship] | None = None,
        engine: PredicateEngine | None = None,
        progress: ProgressReporter | None = None,
        key_sample: int = 20,
        max_workers: int = 3,
    ) -> Assessment:
        """Run enabled rules with bounded parallelism, score, and derive issues."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ASSESS_RUN, environment=ref.environment)

        active_engine = engine or self._default_engine
        if rules is None:
            combined: list[RuleSpec] = []
            if profile is not None:
                combined.extend(self._catalogue.rules_for(profile, relationships or []))
            combined.extend(
                self._repo.list_rules(workspace_id, dataset_id=ref.dataset_id, enabled_only=True)
            )
            rule_list = [r for r in combined if r.enabled]
        else:
            rule_list = [r for r in rules if r.enabled]

        # Persist rules so investigate/get_rule can resolve them later
        for r in rule_list:
            if self._repo.get_rule(workspace_id, r.rule_id) is None:
                self._repo.save_rule(workspace_id, r, dataset_id=ref.dataset_id, version=1)

        total = len(rule_list)
        if progress is not None:
            if progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Assessment cancelled before start")
            progress.report(0.0, f"Starting assessment ({total} rules)")

        results_by_idx: dict[int, RuleResult] = {}

        def _run_one(idx: int, rule: RuleSpec) -> tuple[int, RuleResult]:
            if progress is not None and progress.cancelled():
                raise AppError(ErrorCode.JOB_CANCELLED, "Assessment cancelled")
            col = issue_column_key(rule)
            accepted: set[str] | None = None
            if col is not None:
                accepted = self._repo.get_accepted_values(
                    workspace_id, ref.dataset_id, rule.rule_id, col
                )
            try:
                res = active_engine.evaluate(
                    ref,
                    rule,
                    key_sample=key_sample,
                    accepted_values=accepted or None,
                )
            except AppError as exc:
                if exc.code == ErrorCode.JOB_CANCELLED:
                    raise
                res = RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.FAILED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                    error=exc.message,
                )
            except Exception as exc:
                res = RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.FAILED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                    error=str(exc),
                )
            return idx, res

        if total > 0:
            workers = max(1, min(max_workers, total))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_run_one, idx, r) for idx, r in enumerate(rule_list)]
                for completed, fut in enumerate(as_completed(futures), start=1):
                    if progress is not None and progress.cancelled():
                        for pending in futures:
                            pending.cancel()
                        raise AppError(ErrorCode.JOB_CANCELLED, "Assessment cancelled mid-run")
                    idx, res = fut.result()
                    results_by_idx[idx] = res
                    if progress is not None:
                        progress.report(
                            round(100.0 * completed / total, 2),
                            f"Evaluated {completed} of {total} rules",
                        )

        ordered_results = [results_by_idx[i] for i in range(total)]
        score = score_assessment(rule_list, ordered_results)
        assessment = Assessment(
            assessment_id=new_id(),
            dataset_id=ref.dataset_id,
            version_id=ref.version_id,
            results=ordered_results,
            score=score,
            created_at=self._clock.now(),
        )
        self._repo.save_assessment(workspace_id, assessment)

        prev_issues = self._repo.list_issues(workspace_id, dataset_id=ref.dataset_id)
        derived = derive_issues(
            assessment_id=assessment.assessment_id,
            dataset_id=ref.dataset_id,
            rules=rule_list,
            results=ordered_results,
            previous_issues=prev_issues,
        )
        self._repo.save_issues(workspace_id, ref.dataset_id, derived)

        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="assessment.completed",
            target_type="assessment",
            target_id=assessment.assessment_id,
            detail={
                "dataset_id": ref.dataset_id,
                "version_id": ref.version_id,
                "overall_score": score.overall,
                "rules_evaluated": total,
            },
        )
        return assessment

    def get_assessment(
        self, principal: Principal, *, workspace_id: Id, assessment_id: Id
    ) -> Assessment:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        assessment = self._repo.get_assessment(workspace_id, assessment_id)
        if assessment is None:
            raise not_found("assessment", assessment_id)
        return assessment

    def get_latest_assessment(
        self, principal: Principal, *, workspace_id: Id, dataset_id: Id
    ) -> Assessment:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        assessment = self._repo.get_latest_assessment(workspace_id, dataset_id)
        if assessment is None:
            raise not_found("assessment", dataset_id)
        return assessment

    # ----------------------------------------------------------------- issues
    def list_issues(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        dataset_id: Id | None = None,
        status: IssueStatus | None = None,
    ) -> list[Issue]:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        issues = self._repo.list_issues(workspace_id, dataset_id=dataset_id, status=status)
        return rank_issues(issues)

    def disposition_issue(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        issue_id: Id,
        status: IssueStatus,
        reason: str = "",
    ) -> Issue:
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ISSUE_DISPOSITION)
        updated = self._repo.update_issue_status(
            workspace_id,
            issue_id,
            status,
            reason=reason,
            actor_id=principal.user_id,
        )
        if updated is None:
            raise not_found("issue", issue_id)
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="issue.dispositioned",
            target_type="issue",
            target_id=issue_id,
            detail={"status": status.value},
        )
        return updated

    # ------------------------------------------------------------ investigate
    def list_affected_rows(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        ref: DatasetRef,
        rule_id: Id,
        engine: PredicateEngine | None = None,
        offset: int = 0,
        limit: int = 50,
        keyset_after: dict[str, Any] | None = None,
        search: str | None = None,
        flag_reason: str | None = None,
    ) -> Page[AffectedRow]:
        """Return paged affected rows for a rule, excluding accepted values."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.DATASET_READ)
        if limit < 1 or limit > MAX_PAGE_LIMIT:
            raise validation_error(
                f"limit must be between 1 and {MAX_PAGE_LIMIT}", {"limit": limit}
            )

        rule_entry = self._repo.get_rule(workspace_id, rule_id)
        if rule_entry is None:
            raise not_found("rule", rule_id)
        rule, _ = rule_entry

        col = issue_column_key(rule)
        accepted = (
            self._repo.get_accepted_values(workspace_id, ref.dataset_id, rule_id, col)
            if col is not None
            else set()
        )
        active_engine = engine or self._default_engine
        # Pass extra filters when supported by the engine
        if hasattr(active_engine, "affected_rows"):
            try:
                return active_engine.affected_rows(  # type: ignore[call-arg]
                    ref,
                    rule,
                    offset=offset,
                    limit=limit,
                    keyset_after=keyset_after,
                    search=search,
                    flag_reason=flag_reason,
                    accepted_values=accepted or None,
                )
            except TypeError:
                return active_engine.affected_rows(ref, rule, offset=offset, limit=limit)
        raise validation_error("Engine does not support affected_rows")

    def mark_value_accepted(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        dataset_id: Id,
        rule_id: Id,
        column: str,
        value: str,
        reason: str = "",
    ) -> str:
        """Record a value as accepted/valid for ``(dataset_id, rule_id, column)``."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.ISSUE_DISPOSITION)
        val_hash = self._repo.add_accepted_value(
            workspace_id,
            dataset_id,
            rule_id,
            column,
            value,
            reason=reason,
            actor_id=principal.user_id,
        )
        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="value.accepted",
            target_type="accepted_value",
            target_id=val_hash,
            detail={"dataset_id": dataset_id, "rule_id": rule_id, "column": column},
        )
        return val_hash

    def export_affected_rows(
        self,
        principal: Principal,
        *,
        workspace_id: Id,
        ref: DatasetRef,
        rule_id: Id,
        fmt: Literal["csv", "jsonl"] = "csv",
        engine: PredicateEngine | None = None,
        search: str | None = None,
        flag_reason: str | None = None,
        max_rows: int = DEFAULT_EXPORT_CAP,
        chunk_size: int = 1000,
    ) -> Iterator[str]:
        """Stream affected rows as CSV or JSONL chunks, capped at ``max_rows``."""
        self._check_workspace(principal, workspace_id)
        self._authorizer.require(principal, Permission.REPORT_EXPORT_ROWS)

        rule_entry = self._repo.get_rule(workspace_id, rule_id)
        if rule_entry is None:
            raise not_found("rule", rule_id)
        rule, _ = rule_entry

        col = issue_column_key(rule)
        accepted = (
            self._repo.get_accepted_values(workspace_id, ref.dataset_id, rule_id, col)
            if col is not None
            else set()
        )
        active_engine = engine or self._default_engine

        self._audit_event(
            principal=principal,
            workspace_id=workspace_id,
            action="affected_rows.exported",
            target_type="rule",
            target_id=rule_id,
            detail={"dataset_id": ref.dataset_id, "format": fmt, "max_rows": max_rows},
        )

        def _stream() -> Iterator[str]:
            emitted = 0
            offset = 0
            wrote_header = False
            fieldnames: list[str] = []

            while emitted < max_rows:
                batch_limit = min(chunk_size, max_rows - emitted)
                try:
                    page = active_engine.affected_rows(  # type: ignore[call-arg]
                        ref,
                        rule,
                        offset=offset,
                        limit=batch_limit,
                        search=search,
                        flag_reason=flag_reason,
                        accepted_values=accepted or None,
                    )
                except TypeError:
                    page = active_engine.affected_rows(ref, rule, offset=offset, limit=batch_limit)

                if not page.items:
                    break

                if fmt == "jsonl":
                    lines = [
                        json.dumps(
                            {
                                "key": item.key,
                                "values": item.values,
                                "flag_reason": item.flag_reason,
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                        for item in page.items
                    ]
                    yield "".join(lines)
                else:
                    buf = io.StringIO()
                    if not wrote_header:
                        val_cols = list(page.items[0].values.keys())
                        fieldnames = [*val_cols, "flag_reason"]
                        writer = csv.DictWriter(buf, fieldnames=fieldnames)
                        writer.writeheader()
                        wrote_header = True
                    else:
                        writer = csv.DictWriter(buf, fieldnames=fieldnames)
                    for item in page.items:
                        row_dict = {**item.values, "flag_reason": item.flag_reason}
                        writer.writerow(row_dict)
                    yield buf.getvalue()

                emitted += len(page.items)
                offset += len(page.items)
                if len(page.items) < batch_limit or offset >= page.total:
                    break

        return _stream()
