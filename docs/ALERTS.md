# Being told when something breaks

Faults go to [Sentry](https://sentry.io), which emails the operator. The free Developer plan is enough: one person, 5,000 reports a month, one outside check and one schedule check.

| What | How it is noticed |
|---|---|
| A page or request fails; a background job fails for good; a provider's notice is refused; a caller gets the message-taking fallback; Claude refuses requests; 80% of the site's daily Claude limit is used, then all of it; the app freezes for 5 seconds or more | The app reports it |
| The site is down, its database or Redis can't be reached, or a background job is more than 15 minutes late | Sentry opens `/api/v1/health/working` from outside |
| A night's backup fails, or doesn't start within an hour of its time | The backup says when it starts and ends |

Each fault is reported once a day. One that continues is a new issue, and a new email, the next day (UTC).

## What is sent

Only names and codes from a fixed list in `backend/app/utils/alerts.py`, such as the kind of job, the type of error, the page's pattern (`/customers/{id}`) and the place in the code. Each is dropped unless it looks like one.
Never a message, transcript, name, email address, phone number, business, address visited or the text of an error. A new field in a log line stays out until it is added to that list. For more, look in the hosting log at the time of the report.

We send this ourselves instead of using Sentry's own package, which collects much more by default.

## Turning it on

1. At Sentry, on the free Developer plan, make a project: platform **Python**, no framework. Skip its installation steps. Copy the **DSN** (Settings, Projects, the project, Client Keys).
2. On Railway, set `SENTRY_DSN` to it on **app** and on **backup**, and deploy. It lets its holder send reports, not read them.
3. Send a test: `railway ssh --service app python -m app.operator test-alert`. It should appear in Sentry within a minute.
4. **Alerts:** make sure one emails you when **a new issue is created** and also when **a resolved issue regresses** (either one, not both together), in every environment. Without the first, the test doesn't arrive by email. Without the second, only the first time the site goes down is emailed: Sentry counts every later one as the same issue coming back.
5. **Uptime monitor:** address `https://www.example.com/api/v1/health/working`, every minute, timeout 10 seconds, 3 failures in a row. Give it that alert too.
6. **Backups:** run the backup once (`railway cron run --service backup --yes`). The schedule check `nightly-backup` then appears by itself. Give it that alert too.

Labels at Sentry change; these are from its documentation on 28 December 2026.

## Trying it

| Fault | How | Expected |
|---|---|---|
| A report | `test-alert`, above | An email |
| A stopped app | Change the uptime monitor's URL, not only its name, to `/api/v1/health/nothing-here` for five minutes, then back. Do it twice: the second time tests the "regresses" trigger. This stops nothing | An email each time, then one that it is over |
| A stuck job | `WORKER_IN_API=false` on **app**, at a quiet time (or stop **worker**, once it is a service of its own). Then ask for a password email, as the regular jobs aren't queued while it is off. Wait 20 minutes from then. Emails wait until it is `true` again | An email that the address fails. Once it is `true`, the password email |
| A missed backup | At Sentry, move the time of `nightly-backup` to a few minutes from now (UTC), with a 1 minute grace period. The next real backup puts both back | An email a few minutes after that time |

All four were tried on the live site on 28 and 29 December 2026. In the stuck-job trial the address failed as it should, but no email came, most likely because the alert had only the "new issue" trigger and an earlier trial had used that up. With the second trigger added, a repeat of the stopped-app trial was emailed. It is the same monitor and alert, so the stuck job wasn't tried again.

## When the app freezes

On 23 and 24 December 2026 the health check failed 11 times. Its checks stop waiting after 2 seconds, yet the answers took 4 to 23. So the whole app had stopped, not the database or Redis.
In those hours the app used 1 to 3% of one processor and 0.25 GB, and the database and Redis were idle. All 11 were in one deployment. The 25 since then answered 12,290 health checks, up to 28 December, and none failed.
That fits the hosting machine pausing the app, but the logs can't prove it.

The app now watches for this. The line `app_paused` says how long, and:

- `whole_process` true and `cpu_ms` small: the machine stopped running the app. Ask the host
- `whole_process` false: our code was waiting on something. `at` says where
- `cpu_ms` close to `ms`: our code was busy
