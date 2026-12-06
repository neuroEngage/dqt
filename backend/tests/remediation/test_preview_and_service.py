"""Unit tests for T5.4 Preview, T5.5 Version service, and T5.6 FixPlan state machine."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest

from dq.contracts.enums import Environment, ErrorCode, FixState, Role, SemanticType, SourceKind
from dq.contracts.models import (
    ColumnProfile,
    Principal,
    RecipeStep,
    TableProfile,
)
from dq.platform.db import Base, create_metadata_engine, create_session_factory
from dq.platform.errors import AppError
from dq.remediation.adapters.repo import InMemoryRemediationRepo, SqlRemediationRepo
from dq.remediation.domain.handlers import build_preview
from dq.remediation.domain.state_machine import ALLOWED_TRANSITIONS, validate_transition
from dq.remediation.service import RemediationService
from dq.testing.fakes import FakeAuditLog, FakeAuthorizer, FakeClock, FakeDatasetReader


def _principal(
    user_id: str, roles: list[Role], *, ws: str = "ws1", is_admin: bool = False
) -> Principal:
    return Principal(
        user_id=user_id,
        email=f"{user_id}@example.com",
        workspace_id=ws,
        roles=roles,
        is_admin=is_admin,
    )


def _make_service(
    *,
    use_sql: bool = False,
    on_version_created: list[str] | None = None,
) -> tuple[RemediationService, FakeAuditLog, FakeDatasetReader]:
    reader = FakeDatasetReader()
    audit = FakeAuditLog()
    if use_sql:
        engine = create_metadata_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        repo = SqlRemediationRepo(create_session_factory(engine))
    else:
        repo = InMemoryRemediationRepo()  # type: ignore[assignment]

    def _cb(ver: object) -> None:
        if on_version_created is not None:
            on_version_created.append(getattr(ver, "version_id", ""))

    svc = RemediationService(
        repo=repo,
        reader=reader,
        authorizer=FakeAuthorizer(),
        audit_log=audit,
        clock=FakeClock(datetime(2026, 1, 1, tzinfo=UTC)),
        on_version_created=_cb,
    )
    return svc, audit, reader


@pytest.mark.unit
def test_preview_deterministic_and_masks_pii() -> None:
    df = pl.DataFrame(
        {
            "id": [3, 1, 2],
            "email": ["  bob@corp.com ", "alice@example.com", "  carol@test.org"],
        }
    )
    step = RecipeStep(step_id="1", fix_type="trim", column="email")
    prev = build_preview(
        df,
        step,
        key=["id"],
        limit=10,
        next_version_label="v2",
        masked_columns={"email"},
    )
    assert prev.affected_rows == 2
    assert prev.unresolved_nulls == 0
    assert prev.next_version_label == "v2"
    # Deterministic order by id: row id=2 comes before row id=3
    assert [r.key for r in prev.sample] == [{"id": 2}, {"id": 3}]
    # Never leaks raw email values
    for row in prev.sample:
        assert "carol@test.org" not in str(row.before)
        assert "carol@test.org" not in str(row.after)
        assert "bob@corp.com" not in str(row.before)
        assert "***" in str(row.after)


@pytest.mark.unit
def test_state_machine_exhaustive_illegal_transitions() -> None:
    all_states = list(FixState)
    for src in all_states:
        allowed = ALLOWED_TRANSITIONS[src]
        for dst in all_states:
            if dst in allowed:
                validate_transition(src, dst)
            else:
                with pytest.raises(AppError) as exc_info:
                    validate_transition(src, dst)
                assert exc_info.value.code == ErrorCode.INVALID_STATE_TRANSITION


@pytest.mark.unit
@pytest.mark.parametrize("use_sql", [False, True])
def test_full_fix_workflow_versions_and_audit(use_sql: bool) -> None:
    created_events: list[str] = []
    svc, audit, reader = _make_service(use_sql=use_sql, on_version_created=created_events)

    src_mgr = _principal("u_mgr", [Role.SOURCE_MANAGER])
    analyst = _principal("u_analyst", [Role.ANALYST])
    steward = _principal("u_steward", [Role.DATA_STEWARD])
    admin = _principal("u_admin", [Role.ADMIN], is_admin=True)
    viewer = _principal("u_viewer", [Role.VIEWER])

    reader.register(
        "ds1",
        pl.DataFrame({"id": [1, 2], "email": [" a@b.com ", "c@d.com"]}),
    )

    v1 = svc.register_initial_version(
        src_mgr,
        dataset_id="ds1",
        source_id="src1",
        kind=SourceKind.FILE,
        relation="customers",
        row_key=["id"],
        environment=Environment.PRODUCTION,
    )
    assert v1.label == "v1"

    # Viewer cannot propose
    with pytest.raises(AppError) as e_view:
        svc.create_plan(
            viewer,
            dataset_id="ds1",
            base_version_id=v1.version_id,
            steps=[RecipeStep(step_id="s1", fix_type="trim", column="email")],
        )
    assert e_view.value.code == ErrorCode.FORBIDDEN

    # Preview via service with masked email
    profile = TableProfile(
        dataset_id="ds1",
        version_id=v1.version_id,
        row_count=2,
        columns=[
            ColumnProfile(name="id", data_type="Int64", row_count=2),
            ColumnProfile(
                name="email", data_type="Utf8", semantic_type=SemanticType.EMAIL, row_count=2
            ),
        ],
    )
    prev = svc.preview_fix(
        analyst,
        "ds1",
        v1.version_id,
        RecipeStep(step_id="s1", fix_type="trim", column="email"),
        profile=profile,
    )
    assert prev.next_version_label == "v2"
    assert prev.affected_rows == 1
    assert "a@b.com" not in str(prev.sample[0].before)

    # Create and submit plan
    plan = svc.create_plan(
        analyst,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="s1", fix_type="trim", column="email")],
        profile=profile,
    )
    assert plan.state == FixState.DRAFT

    plan = svc.submit_plan(analyst, plan.plan_id)
    assert plan.state == FixState.PROPOSED

    # Concurrent proposal on same head -> CONFLICT
    plan2 = svc.create_plan(
        analyst,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="s2", fix_type="trim", column="email")],
    )
    with pytest.raises(AppError) as e_conc:
        svc.submit_plan(analyst, plan2.plan_id)
    assert e_conc.value.code == ErrorCode.CONFLICT

    # Self-approval blocked for every role (including Admin proposing their own)
    with pytest.raises(AppError) as e_self:
        svc.approve_plan(analyst, plan.plan_id)
    assert e_self.value.code in (ErrorCode.FORBIDDEN, ErrorCode.MAKER_CHECKER_VIOLATION)

    # Production rule: Admin without DATA_STEWARD cannot approve in PRODUCTION
    with pytest.raises(AppError) as e_prod:
        svc.approve_plan(admin, plan.plan_id)
    assert e_prod.value.code == ErrorCode.FORBIDDEN

    # Steward approves; second approve is idempotent
    approved = svc.approve_plan(steward, plan.plan_id)
    assert approved.state == FixState.APPROVED
    approved_again = svc.approve_plan(steward, plan.plan_id)
    assert approved_again == approved

    # Apply creates v2 with cumulative recipe and fires callback
    applied, v2 = svc.apply_plan(steward, plan.plan_id)
    assert applied.state == FixState.APPLIED
    assert v2.label == "v2"
    assert len(v2.recipe.steps) == 1
    assert v2.version_id in created_events

    # Applied versions are immutable; resolve_ref returns both v1 and v2
    assert svc.resolve_ref(viewer, "ds1", v1.version_id).recipe is None
    v2_ref = svc.resolve_ref(viewer, "ds1", v2.version_id)
    assert v2_ref.recipe is not None and len(v2_ref.recipe.steps) == 1

    # Foreign workspace sees 404 NOT_FOUND
    other_ws = _principal("u_other", [Role.ADMIN], ws="ws_other", is_admin=True)
    with pytest.raises(AppError) as e_ws:
        svc.get_plan(other_ws, plan.plan_id)
    assert e_ws.value.code == ErrorCode.NOT_FOUND

    _verify_revert_and_restore(svc, steward, viewer, plan.plan_id, v2.version_id)
    assert audit.verify_chain()


def _verify_revert_and_restore(
    svc: RemediationService,
    steward: Principal,
    viewer: Principal,
    plan_id: str,
    v2_id: str,
) -> None:
    reverted, v3 = svc.revert_plan(steward, plan_id)
    assert reverted.state == FixState.REVERTED
    assert v3.label == "v3"
    assert len(v3.recipe.steps) == 0

    with pytest.raises(AppError) as e_rev2:
        svc.revert_plan(steward, plan_id)
    assert e_rev2.value.code == ErrorCode.INVALID_STATE_TRANSITION

    v4 = svc.restore_version(steward, "ds1", v2_id)
    assert v4.label == "v4"
    assert len(v4.recipe.steps) == 1
    assert [v.label for v in svc.list_versions(viewer, "ds1")] == ["v1", "v2", "v3", "v4"]


@pytest.mark.unit
def test_reject_requires_reason_and_admin_self_approval_blocked() -> None:
    svc, _, _ = _make_service()
    src_mgr = _principal("u_mgr", [Role.SOURCE_MANAGER])
    admin = _principal("u_admin", [Role.ADMIN], is_admin=True)
    steward = _principal("u_steward", [Role.DATA_STEWARD])

    v1 = svc.register_initial_version(
        src_mgr,
        dataset_id="ds1",
        source_id="src1",
        kind=SourceKind.FILE,
        relation="t",
    )
    plan = svc.create_plan(
        admin,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="s1", fix_type="trim", column="c")],
    )
    svc.submit_plan(admin, plan.plan_id)

    # Admin self-approval blocked by maker-checker
    with pytest.raises(AppError) as e_self:
        svc.approve_plan(admin, plan.plan_id)
    assert e_self.value.code == ErrorCode.MAKER_CHECKER_VIOLATION

    # Reject without reason fails
    with pytest.raises(AppError) as e_reason:
        svc.reject_plan(steward, plan.plan_id, reason="   ")
    assert e_reason.value.code == ErrorCode.VALIDATION_ERROR

    rejected = svc.reject_plan(steward, plan.plan_id, reason="Incorrect column")
    assert rejected.state == FixState.REJECTED
    assert rejected.reason == "Incorrect column"


@pytest.mark.unit
def test_optimistic_concurrency_and_stale_base_rejected() -> None:
    svc, _, _ = _make_service()
    src_mgr = _principal("u_mgr", [Role.SOURCE_MANAGER])
    analyst = _principal("u_analyst", [Role.ANALYST])
    steward = _principal("u_steward", [Role.DATA_STEWARD])

    v1 = svc.register_initial_version(
        src_mgr,
        dataset_id="ds1",
        source_id="src1",
        kind=SourceKind.FILE,
        relation="t",
    )
    p1 = svc.create_plan(
        analyst,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="s1", fix_type="trim", column="c")],
    )
    p_stale = svc.create_plan(
        analyst,
        dataset_id="ds1",
        base_version_id=v1.version_id,
        steps=[RecipeStep(step_id="s2", fix_type="trim", column="c")],
    )
    svc.submit_plan(analyst, p1.plan_id)
    svc.approve_plan(steward, p1.plan_id)
    svc.apply_plan(steward, p1.plan_id)  # head is now v2

    # Submitting stale plan against v1 -> CONFLICT
    with pytest.raises(AppError) as e_stale:
        svc.submit_plan(analyst, p_stale.plan_id)
    assert e_stale.value.code == ErrorCode.CONFLICT
