"""PostgreSQL-backed PredicateEngine implementation via sqlglot + SourceConnector (T4.3)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlglot import exp

from dq.contracts.enums import CheckStatus, PredicateOp
from dq.contracts.models import AffectedRow, DatasetRef, Page, Predicate, RuleResult, RuleSpec
from dq.contracts.ports import Clock, SourceConnector
from dq.platform.clock import SystemClock
from dq.quality.adapters.polars_engine import compute_status
from dq.quality.domain.ast import referenced_columns
from dq.quality.domain.sql_compiler import build_affected_rows_sql, build_evaluation_sql

RecipeSqlBuilder = Callable[[DatasetRef], exp.Select]


_SCHEMA_TABLE_PARTS = 2


class PostgresEngine:
    """``PredicateEngine`` compiling predicates to Postgres SQL via ``sqlglot``."""

    def __init__(
        self,
        connector: SourceConnector,
        *,
        clock: Clock | None = None,
        timeout_s: int = 30,
        recipe_sql_builder: RecipeSqlBuilder | None = None,
    ) -> None:
        self._connector = connector
        self._clock = clock or SystemClock()
        self._timeout_s = timeout_s
        self._recipe_sql_builder = recipe_sql_builder
        self.last_warnings: list[str] = []

    def _resolve_relation(self, ref: DatasetRef) -> str | exp.Select:
        if ref.recipe and ref.recipe.steps and self._recipe_sql_builder is not None:
            return self._recipe_sql_builder(ref)
        return ref.relation

    def _get_columns(self, ref: DatasetRef) -> list[str]:
        parts = ref.relation.split(".", 1)
        schema, table = (
            (parts[0], parts[1]) if len(parts) == _SCHEMA_TABLE_PARTS else ("public", parts[0])
        )
        return [c.name for c in self._connector.columns(schema, table)]

    @staticmethod
    def _check_cross_source_fk(ref: DatasetRef, rule: RuleSpec) -> str | None:
        def _find_fk(pred: Predicate) -> str | None:
            if pred.op == PredicateOp.FK_EXISTS:
                fk_src = pred.args.get("ref_source_id")
                if fk_src and fk_src != ref.source_id:
                    return f"Cross-source FK check skipped ({fk_src} != {ref.source_id})"
            for child in pred.children:
                msg = _find_fk(child)
                if msg:
                    return msg
            return None

        return _find_fk(rule.predicate)

    def evaluate(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        key_sample: int,
        accepted_values: set[str] | None = None,
    ) -> RuleResult:
        """Evaluate ``rule`` against PostgreSQL using ``run_readonly(trusted=True)``."""
        self.last_warnings = []
        cross_msg = self._check_cross_source_fk(ref, rule)
        if cross_msg:
            return RuleResult(
                rule_id=rule.rule_id,
                status=CheckStatus.PASSED,
                checked_rows=0,
                violations=0,
                violation_pct=0.0,
                error=cross_msg,
            )

        try:
            available_cols = self._get_columns(ref)
            missing = sorted(referenced_columns(rule.predicate) - set(available_cols))
            if missing:
                return RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.FAILED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                    error=f"Missing column(s): {', '.join(missing)}",
                )

            key_cols = [k for k in ref.row_key if k in available_cols]
            if not key_cols:
                self.last_warnings.append("unstable keys: dataset has no row_key")

            relation = self._resolve_relation(ref)
            primary_col = rule.columns[0] if rule.columns else None
            count_sql, sample_sql = build_evaluation_sql(
                relation,
                rule.predicate,
                row_key=key_cols,
                now=self._clock.now(),
                key_sample=key_sample,
                available_columns=available_cols,
                accepted_values=accepted_values,
                primary_column=primary_col,
            )

            counts_df = self._connector.run_readonly(
                count_sql,
                limit=1,
                timeout_s=self._timeout_s,
                trusted=True,
            )
            checked_rows = int(counts_df["checked_rows"][0]) if counts_df.height > 0 else 0
            violations = int(counts_df["violations"][0]) if counts_df.height > 0 else 0
            if checked_rows == 0:
                return RuleResult(
                    rule_id=rule.rule_id,
                    status=CheckStatus.PASSED,
                    checked_rows=0,
                    violations=0,
                    violation_pct=0.0,
                )

            status, pct = compute_status(violations, checked_rows, rule)
            failing_keys: list[dict[str, Any]] = []
            if violations > 0 and key_sample > 0:
                sample_df = self._connector.run_readonly(
                    sample_sql,
                    limit=key_sample,
                    timeout_s=self._timeout_s,
                    trusted=True,
                )
                if key_cols:
                    failing_keys = sample_df.select(key_cols).to_dicts()
                else:
                    failing_keys = [{"__row_number": idx + 1} for idx in range(sample_df.height)]

            return RuleResult(
                rule_id=rule.rule_id,
                status=status,
                checked_rows=checked_rows,
                violations=violations,
                violation_pct=round(pct, 6),
                failing_keys_sample=failing_keys,
            )
        except Exception as exc:
            return RuleResult(
                rule_id=rule.rule_id,
                status=CheckStatus.FAILED,
                checked_rows=0,
                violations=0,
                violation_pct=0.0,
                error=str(exc),
            )

    def affected_rows(
        self,
        ref: DatasetRef,
        rule: RuleSpec,
        *,
        offset: int,
        limit: int,
        keyset_after: dict[str, Any] | None = None,
        search: str | None = None,
        flag_reason: str | None = None,
        accepted_values: set[str] | None = None,
    ) -> Page[AffectedRow]:
        """Return a page of failing rows from PostgreSQL via keyset or offset paging."""
        available_cols = self._get_columns(ref)
        key_cols = [k for k in ref.row_key if k in available_cols]
        relation = self._resolve_relation(ref)
        primary_col = rule.columns[0] if rule.columns else None

        total_sql, rows_sql = build_affected_rows_sql(
            relation,
            rule.predicate,
            row_key=key_cols,
            select_columns=available_cols,
            now=self._clock.now(),
            offset=offset,
            limit=limit,
            keyset_after=keyset_after,
            search=search,
            flag_reason=flag_reason,
            available_columns=available_cols,
            accepted_values=accepted_values,
            primary_column=primary_col,
        )

        total_df = self._connector.run_readonly(
            total_sql, limit=1, timeout_s=self._timeout_s, trusted=True
        )
        total = int(total_df["total"][0]) if total_df.height > 0 else 0
        rows_df = self._connector.run_readonly(
            rows_sql, limit=max(1, limit), timeout_s=self._timeout_s, trusted=True
        )

        items: list[AffectedRow] = []
        for idx, row in enumerate(rows_df.to_dicts()):
            key_dict = (
                {k: row[k] for k in key_cols} if key_cols else {"__row_number": offset + idx + 1}
            )
            values_dict = {c: row[c] for c in available_cols if c in row}
            items.append(
                AffectedRow(
                    key=key_dict,
                    values=values_dict,
                    flag_reason=str(row.get("__dq_reason", "")),
                )
            )
        return Page(items=items, total=total, offset=offset, limit=limit)
