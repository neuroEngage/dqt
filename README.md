# Data Quality Workbench: agent pack

Backend-first build plan for Google Antigravity (or any multi-agent coding tool).

## What is in this zip
| Path | Purpose |
|---|---|
| `MASTER_COMMAND.md` | The command for the Manager agent |
| `AGENTS.md` | Rules every agent follows (scope, structure, security, Definition of Done) |
| `docs/ARCHITECTURE.md` | Modules, concepts, null contract, profiling plan, scoring, workflow, RBAC |
| `docs/TEAMS.md` | 11 teams: tasks, owned paths, **edge cases that each need a test**, kickoff lines |
| `backend/src/dq/contracts/` | Frozen types and ports (real, tested code) |
| `backend/pyproject.toml`, `Makefile` | Tooling, lint/type/architecture/test gates (`make check`) |
| `backend/.env.example` | Local settings, no secrets |

## First steps
1. `git init`, copy this pack into the repo root, commit.
2. `cd backend && python -m venv .venv && source .venv/bin/activate && make install`
3. Run `make arch`. It should pass on the empty module skeleton.
4. Open Antigravity on the repo, paste `MASTER_COMMAND.md`'s box into the Manager.
5. Optional: run a local PostgreSQL yourself and set `DQ_TEST_PG_URL` to enable `@pg` tests.

## What this pack does not do
It does not contain the implementation. The agents write it, team by team, against the
contracts. Review each team's report against its edge-case list before merging.
