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
4. **Alerts:** make sure one emails you when **a new issue is created**, in every environment. If the test didn't arrive by email, this is why.
5. **Uptime monitor:** address `https://www.example.com/api/v1/health/working`, every minute, timeout 10 seconds, 3 failures in a row. Give it an alert that emails you.
6. **Backups:** run the backup once (`railway cron run --service backup --yes`). The schedule check `nightly-backup` then appears by itself. Give it an alert that emails you.

Labels at Sentry change; these are from its documentation on 28 December 2026.

## Trying it

| Fault | How | Expected |
|---|---|---|
| A report | `test-alert`, above | An email |
| A stopped app | Point the uptime monitor at `/api/v1/health/nothing-here` for five minutes, then back. This stops nothing | An email, then one that it is over |
| A stuck job | `WORKER_IN_API=false` on **app** for 20 minutes, at a quiet time, with a reminder or sync due. Emails wait until it is `true` again | An email that the address fails |
| A missed backup | Remove the schedule on **backup** for a day, then put it back | An email an hour after its time |

## When the app freezes

On 23 and 24 December 2026 the health check failed 11 times. Its checks stop waiting after 2 seconds, yet the answers took 4 to 23. So the whole app had stopped, not the database or Redis.
In those hours the app used 1 to 3% of one processor and 0.25 GB, and the database and Redis were idle. All 11 were in one deployment. The 25 since then answered 12,290 health checks, up to 28 December, and none failed.
That fits the hosting machine pausing the app, but the logs can't prove it.

The app now watches for this. The line `app_paused` says how long, and:

- `whole_process` true and `cpu_ms` small: the machine stopped running the app. Ask the host
- `whole_process` false: our code was waiting on something. `at` says where
- `cpu_ms` close to `ms`: our code was busy
