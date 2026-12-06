"""Pure RBAC role-to-permission matrix and permission evaluation."""

from __future__ import annotations

from collections.abc import Iterable

from dq.contracts.enums import Environment, Permission, Role

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.SOURCE_MANAGER: frozenset(
        {
            Permission.CONNECTION_MANAGE,
            Permission.DATASET_REGISTER,
            Permission.DATASET_READ,
            Permission.PROFILE_RUN,
            Permission.ASSESS_RUN,
            Permission.COMPARE_RUN,
            Permission.REPORT_READ,
            Permission.REPORT_GENERATE,
        }
    ),
    Role.ANALYST: frozenset(
        {
            Permission.DATASET_READ,
            Permission.PROFILE_RUN,
            Permission.ASSESS_RUN,
            Permission.ISSUE_DISPOSITION,
            Permission.QUERY_RUN,
            Permission.FIX_PROPOSE,
            Permission.COMPARE_RUN,
            Permission.REPORT_READ,
            Permission.REPORT_GENERATE,
        }
    ),
    Role.DATA_STEWARD: frozenset(
        {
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
        }
    ),
    Role.VIEWER: frozenset(
        {
            Permission.DATASET_READ,
            Permission.REPORT_READ,
        }
    ),
}


def has_permission(
    roles: Iterable[Role],
    permission: Permission,
    *,
    environment: Environment | None = None,
    is_admin: bool = False,
) -> bool:
    """Return True if the given roles (or global admin flag) grant ``permission``.

    Edge cases:
    - In ``Environment.PRODUCTION``, ``Permission.FIX_APPROVE`` always requires
      ``Role.DATA_STEWARD`` in ``roles``, even when ``is_admin=True``.
    - Empty ``roles`` with ``is_admin=False`` grants nothing.
    """
    role_set = frozenset(roles)
    if environment == Environment.PRODUCTION and permission == Permission.FIX_APPROVE:
        return Role.DATA_STEWARD in role_set
    if is_admin:
        return True
    return any(permission in ROLE_PERMISSIONS.get(role, frozenset()) for role in role_set)


def permissions_for(
    roles: Iterable[Role],
    *,
    environment: Environment | None = None,
    is_admin: bool = False,
) -> frozenset[Permission]:
    """Return the full set of permissions granted for ``roles`` and ``is_admin``."""
    role_set = frozenset(roles)
    return frozenset(
        perm
        for perm in Permission
        if has_permission(role_set, perm, environment=environment, is_admin=is_admin)
    )
