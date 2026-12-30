# AI Virtual Executive Assistant

A multi-tenant SaaS platform that gives independent contractors and small businesses an AI receptionist and executive assistant:
answering calls, scheduling, email, customer records, documents and follow-up.

> **Status: Phase 4 is built, in test mode.** The assistant answers calls and chats from saved records, holds appointments, and helps with customers, quotes, invoices, email, newsletters, supplies and automations. Businesses choose one of four plans. Payments use test cards only, calls to customers are switched off, and a few checks from Phases 2 and 3 are still open. See the [roadmap](docs/ROADMAP.md).

## Documents

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Components, decisions, assistant safety, call flow, security |
| [Database](docs/DATABASE.md) | Tenant isolation and schema |
| [API](docs/API.md) | Conventions and endpoints |
| [Costs](docs/COSTS.md) | Providers, credentials, estimated margins, external constraints |
| [Phase 1 plan](docs/PHASE_1.md) | Steps, installs, acceptance script |
| [Phase 4 plan](docs/PHASE_4.md) | Steps, price levels and decisions |
| [Backups](docs/BACKUPS.md) | Making them, and bringing one back |
| [Alerts](docs/ALERTS.md) | Being told when something breaks, and what is sent |
| [Security review](docs/SECURITY_REVIEW.md) | What was tried, fixed and accepted, and the weekly package check |
| [Phase 5 plan](docs/PHASE_5.md) | Launch: current steps and decisions |
| [Roadmap](docs/ROADMAP.md) | Five phases with completion criteria |
| [CLAUDE.md](CLAUDE.md) | Working rules for Claude Code |

## Principles

1. **Isolation is enforced by the database**, not only by application code.
2. **The assistant acts only through authorized tools.** Commitments and financial actions always need the owner's approval.
3. **Nothing is invented.** Prices and policies come from stored records, and dashboards show real data or say none exists.
4. **Providers are replaceable.** Each sits behind an interface.

## Planned structure

```
backend/app/    api, auth, models, schemas, services, integrations, agents,
                knowledge_base, telephony, automations, billing, workers, security, utils
backend/        migrations, tests, pyproject.toml, uv.lock, Dockerfile
frontend/src/   components, pages, layouts, hooks, services, contexts, types, utils
docs/  scripts/  .github/workflows/
```

The brief lists `requirements.txt`; the plan uses `pyproject.toml` with `uv.lock` so that installs are exactly reproducible.

## Configuration

Copy `.env.example` to `.env` and fill in values locally. `.env` is ignored by Git. Phase 1 runs without provider keys by using labelled mocks.

## Setup, testing and deployment

Requires [`uv`](https://docs.astral.sh/uv/) and Node.js 24. PostgreSQL 18 and Redis, from Homebrew:

```bash
brew install postgresql@18 redis
```

Start them. `run` lasts until you log out; use `start` instead to have them open at login:

```bash
brew services run postgresql@18 && brew services run redis
```

Create the roles, databases and a private `.env` once, then the tables:

```bash
PATH="$(brew --prefix postgresql@18)/bin:$PATH" scripts/setup-database.sh
```

```bash
cd backend && uv run alembic upgrade head
```

Homebrew's PostgreSQL accepts any local connection without checking passwords. It listens only on this computer, which is
acceptable for development with synthetic data and never for anything else.

Start the API, then the frontend in a second terminal:

```bash
cd backend && uv run uvicorn app.main:create_app --factory --port 8000 --reload
```

```bash
cd frontend && npm ci && npm run dev
```

Open <http://localhost:5173>. API documentation is at <http://localhost:8000/api/v1/docs>.

Locally, no email is sent. Confirmation and reset links appear at <http://localhost:5173/dev/outbox>.

The local `.env` runs background jobs inside the API (`WORKER_IN_API=true`). To run it separately: `cd backend && uv run python -m app.workers`.

Run the tests. The backend tests rebuild the `vea_test` database each time and never touch `vea_dev`:

```bash
cd backend && uv run pytest
```

```bash
cd frontend && npm test
```

Run the acceptance script in a browser. It uses the same test database, so don't run it at the same time as `pytest`:

```bash
cd frontend && npx playwright install chromium --only-shell && npm run e2e
```

Checks on what Claude says are separate and cost money. See [docs/PHASE_1.md](docs/PHASE_1.md#acceptance-script).

The Railway test copy is described in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md). Production deployment is Phase 5.
