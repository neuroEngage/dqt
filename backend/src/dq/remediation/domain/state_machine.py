"""Pure FixPlan state machine and transition validation (ARCHITECTURE section 8)."""

from __future__ import annotations

from dq.contracts.enums import FixState
from dq.contracts.models import FixPlan, Id
from dq.platform.errors import conflict, invalid_state_transition, validation_error

ALLOWED_TRANSITIONS: dict[FixState, frozenset[FixState]] = {
    FixState.DRAFT: frozenset({FixState.PROPOSED}),
    FixState.PROPOSED: frozenset({FixState.APPROVED, FixState.REJECTED}),
    FixState.APPROVED: frozenset({FixState.APPLIED}),
    FixState.REJECTED: frozenset(),
    FixState.APPLIED: frozenset({FixState.REVERTED}),
    FixState.REVERTED: frozenset(),
}


def validate_transition(current: FixState, target: FixState) -> None:
    """Validate ``current -> target``; raise ``INVALID_STATE_TRANSITION`` if illegal."""
    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise invalid_state_transition(current.value, target.value)


def transition_to_proposed(plan: FixPlan, *, head_version_id: Id) -> FixPlan:
    """Transition ``DRAFT -> PROPOSED`` after verifying base version is current head."""
    validate_transition(plan.state, FixState.PROPOSED)
    if plan.base_version_id != head_version_id:
        raise conflict(
            "Base version is no longer the current head; re-propose against the latest version",
            {"base_version_id": plan.base_version_id, "head_version_id": head_version_id},
        )
    return plan.model_copy(update={"state": FixState.PROPOSED})


def transition_to_approved(
    plan: FixPlan,
    *,
    actor_id: Id,
    head_version_id: Id,
) -> tuple[FixPlan, bool]:
    """Transition ``PROPOSED -> APPROVED`` (idempotent if already approved by same actor).

    Returns ``(updated_plan, was_idempotent_noop)``.
    """
    if plan.state == FixState.APPROVED:
        if plan.approved_by == actor_id:
            return plan, True
        raise invalid_state_transition(plan.state.value, FixState.APPROVED.value)

    validate_transition(plan.state, FixState.APPROVED)
    if plan.base_version_id != head_version_id:
        raise conflict(
            "Base version is no longer the current head; plan must be re-proposed",
            {"base_version_id": plan.base_version_id, "head_version_id": head_version_id},
        )
    return plan.model_copy(update={"state": FixState.APPROVED, "approved_by": actor_id}), False


def transition_to_rejected(plan: FixPlan, *, reason: str) -> FixPlan:
    """Transition ``PROPOSED -> REJECTED``. Requires a non-empty ``reason``."""
    validate_transition(plan.state, FixState.REJECTED)
    cleaned = reason.strip()
    if not cleaned:
        raise validation_error("Rejecting a fix plan requires a non-empty reason")
    return plan.model_copy(update={"state": FixState.REJECTED, "reason": cleaned})


def transition_to_applied(
    plan: FixPlan,
    *,
    head_version_id: Id,
    result_version_id: Id,
) -> FixPlan:
    """Transition ``APPROVED -> APPLIED`` after verifying base version is still head."""
    validate_transition(plan.state, FixState.APPLIED)
    if plan.base_version_id != head_version_id:
        raise conflict(
            "Base version is no longer the current head; plan must be re-proposed",
            {"base_version_id": plan.base_version_id, "head_version_id": head_version_id},
        )
    return plan.model_copy(
        update={"state": FixState.APPLIED, "result_version_id": result_version_id}
    )


def transition_to_reverted(plan: FixPlan) -> FixPlan:
    """Transition ``APPLIED -> REVERTED``."""
    validate_transition(plan.state, FixState.REVERTED)
    return plan.model_copy(update={"state": FixState.REVERTED})
