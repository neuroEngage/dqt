"""Public API for the identity, RBAC, and audit module."""

from dq.identity.adapters.repo import IdentityRepository, SqlAuditLog
from dq.identity.api import (
    get_identity_provider,
    get_identity_service,
    require_csrf,
    require_principal,
    router,
)
from dq.identity.authorizer import DefaultAuthorizer
from dq.identity.domain.permissions import ROLE_PERMISSIONS, has_permission, permissions_for
from dq.identity.providers import (
    AuthSession,
    IdentityProvider,
    LocalIdentityProvider,
    OidcIdentityProvider,
)
from dq.identity.service import (
    IdentityService,
    MemberSummary,
    UserSummary,
    WorkspaceSummary,
)

__all__ = [
    "ROLE_PERMISSIONS",
    "AuthSession",
    "DefaultAuthorizer",
    "IdentityProvider",
    "IdentityRepository",
    "IdentityService",
    "LocalIdentityProvider",
    "MemberSummary",
    "OidcIdentityProvider",
    "SqlAuditLog",
    "UserSummary",
    "WorkspaceSummary",
    "get_identity_provider",
    "get_identity_service",
    "has_permission",
    "permissions_for",
    "require_csrf",
    "require_principal",
    "router",
]
