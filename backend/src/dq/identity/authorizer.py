"""Authorizer implementation enforcing RBAC and maker-checker."""

from __future__ import annotations

from dq.contracts.enums import Environment, Permission, Role
from dq.contracts.models import Id, Principal
from dq.identity.domain.permissions import has_permission
from dq.platform.errors import forbidden, maker_checker_violation


class DefaultAuthorizer:
    """Enforces workspace RBAC, production Data Steward approval, and maker-checker."""

    def require(
        self,
        principal: Principal,
        permission: Permission,
        *,
        environment: Environment | None = None,
    ) -> None:
        """Raise ``AppError(FORBIDDEN)`` if ``principal`` lacks ``permission``.

        In ``Environment.PRODUCTION``, ``Permission.FIX_APPROVE`` requires
        ``Role.DATA_STEWARD`` in ``principal.roles`` even for global admins.
        """
        if not has_permission(
            principal.roles,
            permission,
            environment=environment,
            is_admin=principal.is_admin,
        ):
            if environment == Environment.PRODUCTION and permission == Permission.FIX_APPROVE:
                raise forbidden(f"Production approval requires {Role.DATA_STEWARD.value}")
            raise forbidden(f"Missing permission: {permission.value}")

    def require_distinct_actor(self, maker_id: Id, checker_id: Id) -> None:
        """Raise ``AppError(MAKER_CHECKER_VIOLATION)`` when ``maker_id == checker_id``."""
        if maker_id == checker_id:
            raise maker_checker_violation()
