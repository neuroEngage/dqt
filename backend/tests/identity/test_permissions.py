"""Tests for RBAC permission matrix, Authorizer, and maker-checker."""

from __future__ import annotations

import pytest

from dq.contracts.enums import Environment, ErrorCode, Permission, Role
from dq.contracts.models import Principal
from dq.contracts.ports import Authorizer
from dq.identity.authorizer import DefaultAuthorizer
from dq.identity.domain.permissions import ROLE_PERMISSIONS, has_permission, permissions_for
from dq.platform.errors import AppError

EXPECTED_MATRIX: dict[Role, set[Permission]] = {
    Role.ADMIN: set(Permission),
    Role.SOURCE_MANAGER: {
        Permission.CONNECTION_MANAGE,
        Permission.DATASET_REGISTER,
        Permission.DATASET_READ,
        Permission.PROFILE_RUN,
        Permission.ASSESS_RUN,
        Permission.COMPARE_RUN,
        Permission.REPORT_READ,
        Permission.REPORT_GENERATE,
    },
    Role.ANALYST: {
        Permission.DATASET_READ,
        Permission.PROFILE_RUN,
        Permission.ASSESS_RUN,
        Permission.ISSUE_DISPOSITION,
        Permission.QUERY_RUN,
        Permission.FIX_PROPOSE,
        Permission.COMPARE_RUN,
        Permission.REPORT_READ,
        Permission.REPORT_GENERATE,
    },
    Role.DATA_STEWARD: {
        Permission.DATASET_READ,
        Permission.PROFILE_RUN,
        Permission.ASSESS_RUN,
        Permission.ISSUE_DISPOSITION,
        Permission.QUERY_RUN,
        Permission.FIX_PROPOSE,
        Permission.FIX_APPROVE,
        Permission.FIX_REVERT,
        Permission.COMPARE_RUN,
        Permission.REPORT_READ,
        Permission.REPORT_GENERATE,
        Permission.REPORT_EXPORT_ROWS,
    },
    Role.VIEWER: {
        Permission.DATASET_READ,
        Permission.REPORT_READ,
    },
}


@pytest.mark.unit
@pytest.mark.parametrize("role", list(Role))
@pytest.mark.parametrize("permission", list(Permission))
def test_permissions_exhaustive_matrix(role: Role, permission: Permission) -> None:
    expected = permission in EXPECTED_MATRIX[role]
    assert has_permission([role], permission) is expected
    assert (permission in ROLE_PERMISSIONS[role]) is expected


@pytest.mark.unit
def test_production_fix_approve_requires_data_steward() -> None:
    # Admin without DATA_STEWARD cannot approve in production
    assert (
        has_permission(
            [],
            Permission.FIX_APPROVE,
            environment=Environment.PRODUCTION,
            is_admin=True,
        )
        is False
    )
    # Admin with DATA_STEWARD can approve in production
    assert (
        has_permission(
            [Role.DATA_STEWARD],
            Permission.FIX_APPROVE,
            environment=Environment.PRODUCTION,
            is_admin=True,
        )
        is True
    )
    # Admin without DATA_STEWARD CAN approve in staging/dev
    assert (
        has_permission(
            [],
            Permission.FIX_APPROVE,
            environment=Environment.STAGING,
            is_admin=True,
        )
        is True
    )


@pytest.mark.unit
def test_permissions_for_helper() -> None:
    perms = permissions_for([Role.VIEWER])
    assert perms == frozenset({Permission.DATASET_READ, Permission.REPORT_READ})
    assert Permission.FIX_APPROVE not in permissions_for(
        [Role.ANALYST], environment=Environment.PRODUCTION, is_admin=True
    )


@pytest.mark.unit
def test_default_authorizer_conformance_and_maker_checker() -> None:
    auth = DefaultAuthorizer()
    assert isinstance(auth, Authorizer)

    # User holding both Analyst and Steward still cannot approve their own fix
    dual_role = Principal(
        user_id="u-dual",
        email="dual@example.com",
        workspace_id="w1",
        roles=[Role.ANALYST, Role.DATA_STEWARD],
    )
    auth.require(dual_role, Permission.FIX_PROPOSE)
    auth.require(dual_role, Permission.FIX_APPROVE, environment=Environment.PRODUCTION)

    with pytest.raises(AppError) as exc_info:
        auth.require_distinct_actor(dual_role.user_id, dual_role.user_id)
    assert exc_info.value.code == ErrorCode.MAKER_CHECKER_VIOLATION

    auth.require_distinct_actor("u-dual", "u-other")
