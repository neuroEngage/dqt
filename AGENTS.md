# AGENTS.md — rules for every agent working in this repo

Read this file fully before writing any code. If your tool does not load it
automatically, copy it into the workspace rules.

## Scope right now
- **Backend logic and processing first.** Frontend is a minimal shell (team T9, last).
- **No deployment work.** Do not create or edit: Dockerfile, docker-compose, Kubernetes,
  Helm, Terraform, CI/CD workflows, nginx/Traefik/Caddy config, systemd units, cloud
  scripts. Local development only (`make ...`). If you think one is needed, say so in your
  report instead.
- **No LLM or agentic features inside the product.** Every check, fix and summary is
  deterministic and explainable.

## Stack (open source only; permissive licences)
Python 3.11+, FastAPI, Pydantic v2, SQLAlchemy 2, psycopg 3, Alembic, **Polars** (primary
dataframe engine), pandas (only at edges, e.g. a library needs it), DuckDB (tests and
Parquet SQL), sqlglot (SQL parsing and building), Celery + Valkey (behind the `JobRunner`
port), Jinja2 + WeasyPrint (reports), argon2-cffi, cryptography (Fernet).
Do not add a dependency without listing its licence in your report; no GPL/AGPL/SSPL/BSL.

## Modular structure (enforced by `make arch`)
```
src/dq/<module>/
  __init__.py     public API only (what other code may import)
  domain/         PURE logic: no DB, no HTTP, no files, no clock, no randomness
  service.py      orchestrates domain + ports; holds transactions
  adapters/       IO: SQL repos, connectors, file readers, Celery
  models.py       SQLAlchemy ORM tables for this module
  api.py          FastAPI router (thin: validate, authorise, call service)
tests/<module>/   mirrors the source tree
```
1. Feature modules never import each other. They share only `dq.contracts` and `dq.platform`.
2. `dq.contracts` is **frozen**. Need a change? Write a Contract Change Request
   (`docs/ccr/NNN-title.md`: what, why, who is affected) and stop that part of the work.
3. `domain/` is pure and deterministic. Time comes from the `Clock` port, ids from
   `dq.platform.ids`, randomness only from an explicit seed.
4. Anything slow or large reports progress and honours cancellation (`ProgressReporter`).
5. Every module ships an in-memory fake of its ports in `dq/testing/fakes.py`
   (T0 provides the base fakes) so other teams are never blocked.

## Security rules (non-negotiable)
- Never build SQL with string formatting. Values are bound parameters; identifiers go
  through `sqlglot`/SQLAlchemy quoting. No `SELECT *` on source tables.
- Source connections are read-only sessions with a statement timeout. System-generated SQL
  uses `trusted=True`; any user-supplied SQL goes through SQLGuard.
- Secrets (passwords, keys, tokens) never appear in logs, errors, audit events, job
  payloads, API responses or `repr()`. Use `SecretStr` and the redaction filter.
- Sampled data can contain personal data: mask by default (see ARCHITECTURE section 6).
- Authorise in the service layer on every operation; never rely on the UI. Resources in
  another workspace answer 404, not 403.
- Deny by default: a new endpoint with no permission declared fails the route test.

## Quality bar (Definition of Done for every task)
1. Code complete, no `TODO`/`pass`/`NotImplementedError` stubs, no commented-out code.
2. Every edge case listed for your team in `docs/TEAMS.md` has at least one test.
3. `make check M=<your module>` is green: ruff, mypy strict, import-linter, pytest
   with at least 85% coverage on `domain/`.
4. Unit tests need no network, no Docker, no running database. Tests that need
   PostgreSQL are marked `@pytest.mark.pg` and read `DQ_TEST_PG_URL`; they skip if unset.
5. Public functions have type hints and a docstring stating the edge-case behaviour.
6. Update the module README (`src/dq/<module>/README.md`): purpose, public API, decisions.
7. Report using the format in `MASTER_COMMAND.md`.

## Working rules
- Work only inside your own worktree/branch and the paths your team owns.
- Small commits, imperative messages (`profiling: add polars histogram`).
- When the spec is ambiguous, choose the safest behaviour, document it in the module
  README, and list it under "Decisions" in your report. Do not stop to ask unless the
  question appears in `MASTER_COMMAND.md` under "Open decisions".
- Do not refactor or reformat files you do not own.
