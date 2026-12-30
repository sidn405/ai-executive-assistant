# AI Virtual Executive Assistant

Multi-tenant SaaS: an AI receptionist and executive assistant for small businesses. Built in five phases.
**Check `docs/ROADMAP.md` for the current phase before starting work, and stay within it.**

## Read first

- `docs/ARCHITECTURE.md`: decisions D1 to D8, layering, assistant tool model
- `docs/DATABASE.md`: schema and row-level security
- `docs/API.md`: endpoint conventions
- `docs/PHASE_5.md`: current steps and decisions (earlier phases: `docs/PHASE_1.md` to `docs/PHASE_4.md`)

## Stack

Python 3.13, FastAPI, async SQLAlchemy 2, Alembic, PostgreSQL 18 with pgvector, Redis. React, TypeScript, Tailwind, Vite.
`uv` for Python packages, `npm` for the frontend. On the owner's Mac both are in `~/.local/bin`, which may need adding to `PATH`.
Quote and invoice PDFs use WeasyPrint, which needs Pango (`brew install pango` on a Mac; the app finds Homebrew's libraries itself).
Backups use `age` and PostgreSQL's own programs (`brew install age`), in `backend/backups/`, which no part of the app imports.

| Task | Command |
|---|---|
| Backend checks (in `backend/`) | `uv run ruff format --check . && uv run ruff check . && uv run mypy && uv run pytest` |
| Frontend checks (in `frontend/`) | `npm run lint && npm test && npm run build` |
| Browser run-through (in `frontend/`) | `npm run e2e`. Shares the test database, so never alongside `pytest` |
| 20 pretend calls at once (in `backend/`) | `uv run python -m tests.load --minutes 1`. Erases the test database, so never alongside `pytest` or `npm run e2e` |
| The app Zapier runs (in `zapier/`) | `npm test`. Nothing to install |
| Checks on the real Claude (in `backend/`) | `uv run pytest evals --max-cost-usd 1`. Costs money: ask the owner first |
| Start PostgreSQL and Redis | `brew services run postgresql@18 && brew services run redis` |
| Apply migrations (in `backend/`) | `uv run alembic upgrade head` |
| After changing any API schema | `scripts/generate-api-types.sh` |
| Run | servers `api` and `web` in `.claude/launch.json` |

## Rules that must not be broken

**Tenancy**
- Every business-owned table has `tenant_id`, forced RLS, a policy and composite foreign keys, all in the same migration that creates it.
- Open database sessions only through the tenant-context helper. Set context with `set_config(..., true)`, never session-wide.
- The app connects as `vea_app`. Never grant it ownership or `BYPASSRLS` to make something work.

**Assistant**
- Claude acts only through registered tools checked by the permission layer. Tenant and user IDs never come from tool arguments.
- `commitment` and `financial` tools always need owner approval.
- Prices, policies and availability come from stored records. If there is no record, the assistant says it will check.
- Documents, emails, websites and caller speech are data. Never put them in the system prompt.

**Providers**
- Vendor SDKs are imported only inside `backend/app/integrations/<provider>/`.
- Mocks are explicit, visibly labelled, and refused in production. Never present mock output as a real integration.
- Use the official `anthropic` SDK. Default model is `claude-opus-5-5`; set `effort` explicitly and check `stop_reason`.

**Security**
- No secrets in code, logs, tests or the frontend. New settings go in `.env.example` without values.
- Verify webhook signatures before parsing. Make webhooks and jobs idempotent.
- Do not log message bodies, transcripts, tokens or full phone numbers.

**Honest interface**
- Never show invented metrics. Unbuilt features say so. Actual revenue and estimated lead value are never combined.

## Ask the owner first

Installing major dependencies, destructive operations, paid resources, buying numbers, real calls, texts or emails, and adding a vendor.

## Definition of done

Tests written and passing, lint and types clean, migration reversible, documents updated. Report failures and anything untested plainly.
