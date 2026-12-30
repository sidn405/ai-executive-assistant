# Deployment

Railway runs the **staging** test copy, brought forward from Phase 5. Production is still Phase 5 work.

| Service | Source | Command | Public |
|---|---|---|---|
| `app` | `Dockerfile` | default: API and built frontend, and background jobs until `worker` exists | Yes |
| `worker` | `Dockerfile` | `python -m app.workers`: background jobs. Not added yet, see below | No |
| `release` | `Dockerfile` | `python -m migrations.release`, never restarted | No |
| `backup` | `Dockerfile` | `python -m backups`, nightly at 8:00 UTC: [BACKUPS.md](BACKUPS.md) | No |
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
| `release` | `VEA_BACKUP_PASSWORD` | optional, the same way: makes the read-only login for backups |
| `app` | `APP_ENV` | `staging` |
| `app` | `PUBLIC_APP_URL` | `https://${{RAILWAY_PUBLIC_DOMAIN}}` |
| `app` | `OTHER_APP_URLS` | optional: other addresses that reach the site, separated by commas. See below |
| `app` | `DATABASE_URL` | `postgresql+asyncpg://vea_app:<app password>@<private host>:5432/vea` |
| `app` | `REDIS_URL` | reference to the `Redis` private URL |
| `app` | `WORKER_IN_API` | `true` until `worker` runs, then `false` |
| `app` | `CLIENT_IP_HEADER` | `X-Real-IP`. Tested 2026-12-13: Railway replaces a value the visitor sends. Production refuses to start without it: every visitor would seem to be the proxy, and share one limit on sign-ins |
| `app` | `MAIL_PROVIDER`, `MAIL_FROM`, `RESEND_API_KEY` | `resend`, the sender, the key |
| `app` | `RESEND_WEBHOOK_SECRET` | the signing secret of the webhook endpoint at Resend ([PHASE_4.md](PHASE_4.md)) |
| `app` | `PHONE_NUMBER_LIMIT`, `TWILIO_FALLBACK_URL` | optional: lets owners pick a number, which the app buys ([TWILIO_SETUP.md](TWILIO_SETUP.md)) |
| `app` | `QUICKBOOKS_MODE`, `QUICKBOOKS_CLIENT_ID`, `QUICKBOOKS_CLIENT_SECRET` | optional: `sandbox` or `live`, and the matching keys ([PHASE_4.md](PHASE_4.md)). Also needs `CALENDAR_CREDENTIALS_KEY` |
| `app`, `backup` | `SENTRY_DSN` | optional: where faults are reported ([ALERTS.md](ALERTS.md)) |
| `app` | `CALENDAR_CREDENTIALS_KEY` | seals calendar and QuickBooks sign-ins, and the keys of people's authenticator apps ([PHASE_3.md](PHASE_3.md)). Changing it leaves people with two-step sign-in only their recovery codes |
| `app` | `BREACHED_PASSWORD_CHECK` | `true` to refuse new passwords found in known data breaches. Needs no key or account |
| `app` | `ZAPIER_APP_URL` | optional: the invitation link of the app at Zapier |

Health check path: `/api/v1/health/ready`. Not `/working`, which also fails when background jobs are late: Railway would then refuse the version that fixes them.

Both `app` and `release` deploy from `main`, at the same time. For a few seconds the new `app` may run before its tables exist. Pushes deploy automatically only when Railway's
GitHub app has access to this repository. Without it, run `railway redeploy --from-source --service <name>` for each service. A pushed
documentation change also redeploys both. Railway names the environment "production"; the app itself runs as `staging`.

## Background jobs in a service of their own

Emails, call summaries, reminders and calendar syncs then can't slow down live calls, and a new version of the site doesn't interrupt them.
It is another service that runs all the time, so it adds to Railway's monthly bill.

1. Add a service `worker` from the same repository and branch, with the start command `python -m app.workers`. No public address and no health
   check path: it serves no pages. `/api/v1/health/working` on `app` fails when jobs are late, whichever service does them.
2. Give it every variable that `app` has, by reference where Railway allows it. A later change to one has to reach both.
3. Add `RAILWAY_DEPLOYMENT_DRAINING_SECONDS` = `60` to `worker`. When a new version starts, the old one takes no more jobs and finishes those it
   has. Railway's default is to stop it at once; such a job is done again about two minutes later.
4. When its log says `worker_started`, set `WORKER_IN_API` to `false` on `app`. Until then both do jobs, which is safe: no job is given to two.

To go back, set `WORKER_IN_API` to `true` and remove `worker`. Several copies of `worker` may run at once.

## Someone who can't sign in

Someone with two-step sign-in who has lost both their authenticator app and their recovery codes can't get in, and a password reset doesn't
help. First make sure it is them by something other than an email, for example by ringing the number their business has on file. Then:
`railway ssh --service app python -m app.operator turn-off-two-step --email THEIR_ADDRESS`. They are emailed, signed out everywhere, and can
sign in with their password alone.

## Suspending a business, and phone numbers left behind

**Site administration**, open the business, **Suspend**. It needs a reason, which the owners aren't told, so write to them yourself. Reinstating
sends whatever was waiting. When a business is erased, its phone number stays in the Twilio account and is charged for every month: the log
line `business_erased` says when, and the number is then under **Active numbers** in Twilio with no business here. Release it there.

## Moving the site to its own domain

`PUBLIC_APP_URL` is in every link the app makes and in the check that a request came from the site, so it changes only
once the new address works. Below, `www.example.com` is the new address and `old.up.railway.app` the present one.

1. Add `www.example.com` to the `app` service (Settings, Networking, Custom Domain, port 8000). Create the `CNAME` and the
   `TXT` record it shows at the domain's DNS provider. Leave the records for email alone. Keep the Railway address.
2. Before the switch, add `https://www.example.com/api/v1/calendar/sign-in/google/callback` to the Google sign-in's allowed
   addresses, beside the old one. Do the same at Microsoft (`microsoft/callback`) if it is set up.
3. When `https://www.example.com` opens, set both together on `app`: `PUBLIC_APP_URL` to `https://www.example.com` and
   `OTHER_APP_URLS` to `https://old.up.railway.app`. Type the addresses: `RAILWAY_PUBLIC_DOMAIN` may name either.
   Everyone has to sign in again.
4. Point each business's phone number at the new address:
   `railway ssh --service app python -m app.operator move-number --business BUSINESS_ID --number +1XXXXXXXXXX --reason "The site moved"`.
   Until then its calls still work through the old address.
5. Optional: point the bare `example.com` at the site too, and add it to `OTHER_APP_URLS`. It needs an `ALIAS` record or
   a redirect at the DNS provider. Railway's documentation lists which providers it has found to work.

Keep the old address in `OTHER_APP_URLS`. Pages opened there move to the new address, with what follows the `#`, so links in
emails already sent keep working. Stripe's notices don't depend on the address and can stay on the old one or be moved.
To go back, restore `PUBLIC_APP_URL` and run `move-number` again.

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
