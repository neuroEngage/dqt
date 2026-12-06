# `dq.identity` — Identity, RBAC, and Audit Log

## Purpose
Manages authentication, workspace-scoped RBAC, maker-checker enforcement, and an append-only hash-chained audit log.

## Public API
Exported from `dq.identity`:
- **Permissions (pure)**: `ROLE_PERMISSIONS`, `has_permission`, `permissions_for`
- **Authorization**: `DefaultAuthorizer` (implements `dq.contracts.ports.Authorizer`)
- **Authentication**: `IdentityProvider`, `LocalIdentityProvider`, `OidcIdentityProvider`, `AuthSession`
- **Audit**: `SqlAuditLog` (implements `dq.contracts.ports.AuditLog`)
- **Service & DTOs**: `IdentityService`, `IdentityRepository`, `UserSummary`, `WorkspaceSummary`, `MemberSummary`
- **FastAPI Router & Dependencies**: `router`, `get_identity_provider`, `get_identity_service`, `require_principal`, `require_csrf`

## Decisions & Edge-Case Behaviour
- **Timing & Enumeration Protection**: Unknown emails and wrong passwords both execute an argon2id verification against a dummy hash and return the identical `"Invalid email or password"` message.
- **Session Storage & Rotation**: Session tokens are 256-bit random (`secrets.token_urlsafe(32)`); only their SHA-256 hex digest is stored in `sessions.token_hash`. Logging in with an existing session cookie revokes (rotates) the previous session.
- **CSRF Protection**: Unsafe HTTP methods (`POST`, `DELETE`, etc., except `/auth/login`) require a matching `dq_csrf` cookie and `X-CSRF-Token` header, verified against the session's stored `csrf_token_hash`.
- **Workspace Isolation**: Accessing or switching to a workspace the user is not a member of (unless global `is_admin=True`) raises `NOT_FOUND` (404) rather than 403.
- **Last Admin Protection**: Demoting or disabling the last active global admin raises `CONFLICT` (409).
- **Production Approval Rule**: `Permission.FIX_APPROVE` in `Environment.PRODUCTION` requires `Role.DATA_STEWARD` in the active workspace's roles, even for global admins.
- **Audit Log Chain**: `SqlAuditLog.record()` serializes writes with a lock (and `FOR UPDATE` on non-SQLite dialects) to preserve a single linear hash chain. Secret keys in `detail` are redacted before persistence.
