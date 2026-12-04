# Architecture

ScoutSphere is a **modular monolith**: one FastAPI backend, one Next.js frontend, PostgreSQL as the
source of truth, Redis for cache/queues. Decisions that override the original blueprint are in
[PRD.md](PRD.md) section 0.

```
Browser -> Next.js (3000) -> FastAPI /api/v1 (8000) -> PostgreSQL (SQLAlchemy 2 async)
                                                    -> Redis
```

## Backend layout (`backend/app`)

| Dir | Purpose |
|---|---|
| `api/v1` | Thin route handlers only; no business logic |
| `core` | Settings (pydantic-settings), logging (structlog JSON) |
| `db` | `Base`, naming convention, UUID/timestamp mixins, async session |
| `models` | SQLAlchemy models; imported in `models/__init__.py` for Alembic |
| `schemas` | Pydantic request/response models |
| `repositories` | All database access; tenant-scoped helpers arrive in Phase 1 |
| `services` / `modules` | Business logic per domain; the AI agent calls these same services |
| `agent` | AI agent: `llm` (provider seam: OpenRouter via the OpenAI-compatible `ChatOpenAI`, or a scripted mock), `registry` (typed tools with permissions and risk, plus the single executor that validates, authorizes, runs and audits each call), `tools` (29 read and analysis tools over services), `runner` (LangGraph loop model → tools → model, streamed as SSE), `conversations`, `prompt`, `testing` (scripted, streaming chat model) |
| `permissions` | RBAC constants and `AuthContext` (Phase 1) |
| `workers` | Celery tasks (added with first background job) |

## Decisions

- **Conversation history lives in our own tables, not a LangGraph checkpointer.** Each turn rebuilds the graph around the user's `AuthContext` and replays recent messages (older tool results shortened). One source of truth; a checkpointer can be added if approvals need to pause a graph mid-run.
- **Agent tools never get their own data path.** A tool validates its arguments with Pydantic and calls a service with the user's own `AuthContext`. Tools the user lacks permission for are not offered to the model. Write tools (risk `low` / `sensitive`) never run from model output: the executor returns `approval_required`, and only an authenticated approval bound to the arguments' hash can run them.
- **Async SQLAlchemy (asyncpg) for the app, sync psycopg2 for Alembic.** Alembic derives its URL from the same settings.
- **Constraint naming convention** on `Base.metadata` so migrations are deterministic.
- **UUID primary keys, timezone-aware timestamps** via mixins.
- **Baseline migration** enables `pgcrypto`, `pg_trgm` (fuzzy search/duplicate detection) and `citext`.
- **Health:** `/health` is liveness (no dependencies); `/health/ready` checks Postgres and Redis and returns 503 if either is down.
- **Host ports** 5433/6380 avoid clashes with local Postgres/Redis; services bind to 127.0.0.1 only.
- **Infrastructure on demand:** Celery, Qdrant, object storage and WebSockets are not present until a phase needs them.
- **Frontend** uses the Next.js App Router with Tailwind; shadcn/ui, TanStack Query and form libraries are added in Phase 1 with the first real screens.

## Phase 1: identity and authorization

- Tables: `users` (citext email), `user_sessions` (hashed rotating refresh tokens, token families), `roles`, `permissions`, `role_permissions`, `organizations`, `organization_members`, `audit_logs`.
- Argon2id password hashing; unknown-email logins still run one hash verification to avoid a timing oracle.
- Backend permission checks use the code catalog; the DB tables mirror it for admin/reporting use.
- Frontend keeps the access token in memory only and restores sessions from the refresh cookie on load. Route guards are UX; the backend is the enforcement point.
- Tests run against a throwaway `scoutsphere_test` database created from the Alembic migrations, so migrations are exercised on every run.
- Not yet done (planned): rate limiting on login, password recovery, email verification, invitations (Phase 2).
