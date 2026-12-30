# Roadmap

| Phase | Status |
|---|---|
| Planning | Approved |
| 1. Foundation | Complete, 14 December 2026. The checks on the real Claude passed 11 of 11 |
| 2. AI telephone receptionist | Built and live on one real number. Four checks wait for real calls by the owner. See [PHASE_2.md](PHASE_2.md) |
| 3. Business management | In progress. Plan approved 15 December 2026; the calendar, email and storage choices are decided at their steps. See [PHASE_3.md](PHASE_3.md) |
| 4. Automation and monetization | In progress. Plan approved 23 December 2026, with four price levels. See [PHASE_4.md](PHASE_4.md) |
| 5. Production deployment | In progress: [plan](PHASE_5.md) approved 27 December 2026 |

A phase is complete when every criterion is demonstrated, its tests pass, and the documents match what was built.

## Phase 1: Foundation

Accounts, tenant isolation, business profile, assistant configuration, text assistant, initial dashboard. Details in [PHASE_1.md](PHASE_1.md).

Known limits: a single conversation cannot be deleted, prices are in US dollars only, and the audit
trail is recorded but has no page (it is in the download). None is scheduled yet.

## Phase 2: AI telephone receptionist

Incoming calls, greeting and disclosure, retrieval, customer intake, minimal customer records, summaries, owner notifications, transfers,
message-taking, answering rules, spam screening, approvals.

- [x] A real call reaches the assistant and creates a customer record, summary and owner notification (15 December 2026)
- [ ] Median response under 1.5 s and p95 under 2.5 s over at least 50 measured turns
- [ ] Caller can interrupt, and the assistant does not assume unheard speech was heard
- [ ] Transfer works; an unanswered transfer returns to message-taking
- [ ] With Claude or the WebSocket deliberately disabled, a caller can still leave a message (automated tests pass; not yet tried on a real call)
- [x] Forged or replayed webhooks have no effect (automated tests; the live site refuses unsigned requests)

**Needs:** Twilio account and number, a public tunnel, and your approval before any real call or purchase.

## Phase 3: Business management

Full customer records and merging, leads, calendars, appointments, tasks, email, documents, invoices, document upload, vector retrieval, briefings,
owner voice commands.

- [ ] Fifty simultaneous attempts on one slot produce exactly one booking
- [ ] Appointments sync both ways with a real Apple iCloud and Google calendar (Outlook isn't offered: owner's decision, 30 December 2026)
- [ ] No email leaves without approval or an explicit category rule
- [ ] Every generated document type previews, downloads and carries the business's branding
- [ ] Retrieval meets an agreed accuracy on a test set, with no cross-tenant results

**Needs:** Google and Microsoft applications, an embeddings decision. Begin Google verification and 10DLC registration during Phase 2.

## Phase 4: Automation and monetization

Plan limits, usage, platform administration, Stripe, a public home page, automation engine, newsletters, supplies, QuickBooks and Zapier, outbound calls, remaining industry templates.
Steps in [PHASE_4.md](PHASE_4.md).

- [x] Replayed triggers run once; a self-triggering automation stops at its depth limit (step 4.7)
- [x] Nobody who hasn't agreed, or has unsubscribed, can be sent a newsletter (step 4.8)
- [x] No order to a supplier leaves without the owner's approval (step 4.9)
- [x] A connection to QuickBooks or Zapier reaches one business only, and can be ended at any time (step 4.10)
- [x] No outbound call is possible without consent, within-hours and purpose checks (step 4.11; switched off until the owner switches it on)
- [x] Upgrade, downgrade, cancellation, failed payment and overage work in Stripe test mode (step 4.3; what was only tested with pretend payments is listed there)
- [x] Plans and allowances can be changed without a deployment (step 4.13, on the admin page)
- [x] Every administrator view of subscriber data is logged with a reason (step 4.2; the list of businesses, which has totals only, is logged without one)

## Phase 5: Production deployment

A staging test copy was brought forward at the owner's request ([DEPLOYMENT.md](DEPLOYMENT.md)). Remaining: production on Railway, domain, security and load testing. Built so far: guided 16-step setup, backups, monitoring, optional MFA, data export and deletion, and draft terms and privacy pages ([PHASE_5.md](PHASE_5.md)).

- [x] A backup has been restored and verified, with the time recorded ([BACKUPS.md](BACKUPS.md), 28 December 2026)
- [x] Security review has no open high or critical findings ([SECURITY_REVIEW.md](SECURITY_REVIEW.md), 30 December 2026)
- [x] Target concurrent calls sustained within the latency target (20 for 30 minutes, 30 December 2026, with a pretend Claude at an assumed speed: [LOAD_TEST.md](LOAD_TEST.md))
- [ ] A non-technical tester completes onboarding unaided
- [ ] The owner has read and approved the terms, privacy policy and call disclosures

Steps, decisions and what only the owner can do: [PHASE_5.md](PHASE_5.md).

Carried here from earlier steps:

- ~~Tell the app each visitor's real address~~ Done: `CLIENT_IP_HEADER`, which production requires. `FORWARDED_ALLOW_IPS` isn't needed
- Run `python -m app.workers` as its own service with `WORKER_IN_API=false`. Built and tested in step 5.7; adding the service waits for the owner ([DEPLOYMENT.md](DEPLOYMENT.md))
- ~~Delete finished outbox rows on a schedule~~ Done in step 5.7: after 90 days

## Requirements map

| Brief section | Phase |
|---|---|
| 2 Assistant customization | 1 (voice preview in 2) |
| 3 Incoming calls, number management | 2 |
| 3 Outgoing calls | 4 |
| 4 Email | 3 |
| 5 Calendar and appointments | 3 |
| 6 Customer records | 2 minimal, 3 full |
| 7 Executive assistant and tasks | 1 text chat, 3 actions, briefings and voice |
| 8 Knowledge base | 1 FAQs, 3 uploads, websites and vectors |
| 9 Documents and invoices | 3 |
| 10 Dashboard | 1 foundation, extended every phase |
| 11 Onboarding | 1 essentials, 5 complete |
| 12 Industry templates | 1 cleaning and general, 4 the other 15 |
| 13 Automations | 4; what isn't built is in [PHASE_4.md](PHASE_4.md#asked-for-in-the-brief-and-not-built) |
| 14 Billing | 4, likewise |
| 15 Platform administration | 4, likewise |
| 16 Security | 1 baseline, every phase, 5 verification |
| 19 Demonstration | 1 text, 2 telephone, 5 recorded walkthrough |
