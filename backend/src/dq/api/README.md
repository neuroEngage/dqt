# `dq.api` — API Composition Root (T8)

## Purpose
`dq.api` is the FastAPI composition root for the Data Quality Workbench backend. It wires all feature modules (`identity`, `sources`, `profiling`, `quality`, `remediation`, `insights`, `jobs`) under `/api/v1` (plus `/health`), configures security middleware, enforces cookie-based authentication and double-submit CSRF protection, and exports the OpenAPI schema for the frontend client.

## Public API
- `create_app(settings=None, *, use_fakes=False, rate_limiter=None) -> FastAPI`: Application factory.
- `AppContainer`, `build_container(settings, *, use_fakes=False)`: Composition root wiring repositories, adapters, and services.
- `require_principal`, `require_csrf`, `require(permission)`, `resolve_workspace`: Authentication, CSRF, RBAC, and workspace isolation dependencies.
- `SlidingWindowRateLimiter`: In-memory sliding-window rate limiter for login and connection test endpoints.

## Key Decisions
1. **Error Envelope**: All failures (`AppError`, `RequestValidationError`, `StarletteHTTPException`, and unhandled `Exception`) return `{"code", "message", "details", "request_id"}` with no stack traces or SQL leaked.
2. **Pre-buffering Body-Size Limit**: `BodySizeLimitMiddleware` inspects `Content-Length` at the ASGI layer before reading any request body, returning `413` with `FILE_TOO_LARGE` when exceeded.
3. **Method-Aware CSRF**: `require_principal` validates the `dq_session` cookie on all requests and additionally enforces the double-submit `dq_csrf` cookie + `X-CSRF-Token` header on unsafe HTTP methods (`POST`, `PUT`, `PATCH`, `DELETE`).
4. **Rate Limiting**: `RateLimitMiddleware` applies an in-memory sliding-window limit to `POST /api/v1/auth/login` (20 req/min) and `POST /api/v1/sources/connections/{id}/test` (15 req/min), returning `429` with `Retry-After`.
5. **Fakes Mode (`use_fakes=True`)**: Uses an in-memory SQLite engine (`StaticPool`) for relational repositories alongside in-memory repositories and `FakeSecretVault` / `FakeAuthorizer` so integration tests run with zero external database or broker dependencies.
6. **Stable Operation IDs**: `_stable_operation_id` generates `<tag>_<route.name>` for routes without an explicit `operation_id`, ensuring deterministic `docs/openapi.json` output.
