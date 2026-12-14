# Deployment

Railway runs the **staging** test copy, brought forward from Phase 5. Production is still Phase 5 work.

| Service | Source | Command | Public |
|---|---|---|---|
| `app` | `Dockerfile` | default: API, built frontend and mail worker | Yes |
| `release` | `Dockerfile` | `python -m migrations.release`, never restarted | No |
| `Postgres` | PostgreSQL **18 or newer** | | No |
| `Redis` | Railway's Redis | | No |

`release` creates the `vea` database and its two roles, then applies migrations. It is separate because it holds the
administrator and owner passwords. `app` only ever receives the restricted `vea_app` login. `release` is safe to run again,
and must finish before an `app` version that needs a new table serves requests.

## Settings

| Service | Variable | Value |
|---|---|---|
| `release` | `ADMIN_DATABASE_URL` | reference to the `Postgres` private URL |
| `release` | `VEA_OWNER_PASSWORD`, `VEA_APP_PASSWORD` | `openssl rand -hex 24`, one each |
| `app` | `APP_ENV` | `staging` |
| `app` | `PUBLIC_APP_URL` | `https://${{RAILWAY_PUBLIC_DOMAIN}}` |
| `app` | `DATABASE_URL` | `postgresql+asyncpg://vea_app:<app password>@<private host>:5432/vea` |
| `app` | `REDIS_URL` | reference to the `Redis` private URL |
| `app` | `WORKER_IN_API` | `true`, while there is one copy of `app` |
| `app` | `CLIENT_IP_HEADER` | `X-Real-IP`. Tested 2026-12-13: Railway replaces a value the visitor sends |
| `app` | `MAIL_PROVIDER`, `MAIL_FROM`, `RESEND_API_KEY` | `resend`, the sender, the key |

Health check path: `/api/v1/health/ready`.

Both `app` and `release` deploy from `main`, at the same time. For a few seconds the new `app` may run before its tables exist. Pushes deploy automatically only when Railway's
GitHub app has access to this repository. Without it, run `railway redeploy --from-source --service <name>` for each service. A pushed
documentation change also redeploys both. Railway names the environment "production"; the app itself runs as `staging`.

## Email on staging

New accounts must confirm their address, and the local outbox page does not exist when deployed, so nobody can finish
signing up until Resend is set. Without a verified domain, use `MAIL_FROM=onboarding@resend.dev`. Resend then delivers
[only to the address that owns the Resend account](https://resend.com/docs/knowledge-base/403-error-resend-dev-domain).

## Claude on staging

The assistant runs on the labelled mock until these are set on `app`. It then costs money for every reply.

| Variable | Value |
|---|---|
| `ANTHROPIC_API_KEY` | a key from the Claude Console, entered by its owner |
| `LLM_PROVIDER` | `anthropic` |
| `LLM_TENANT_DAILY_SPEND_LIMIT_USD` | optional, default 1 for each business |
| `LLM_DAILY_SPEND_LIMIT_USD` | optional, default 5 for the whole site |

The limits reset at midnight UTC. Set a spending limit in the Claude Console as well: ours relies on the prices in
`integrations/anthropic/model.py`, checked in December 2026. Only models listed there can be chosen.

Use made-up customer details only.
