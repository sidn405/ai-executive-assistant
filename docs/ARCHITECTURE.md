# System Architecture

Status: agreed design, December 2026. Only part of it is built; see [ROADMAP.md](ROADMAP.md) for what exists.

## 1. Shape of the system

```mermaid
flowchart LR
  Owner[Business owner browser] -->|HTTPS| Edge[Frontend service: static React + /api proxy]
  Caller[Caller] --> Twilio
  Twilio -->|signed webhooks, WSS| API
  Edge --> API[FastAPI service]
  API --> PG[(PostgreSQL, RLS)]
  API --> Redis[(Redis)]
  API --> Claude[Claude API]
  Worker[Worker service] --> PG
  Worker --> Redis
  Worker --> Claude
  Worker --> Out[Resend, Twilio, Google, Microsoft, Stripe, QuickBooks, Zapier]
```

A **modular monolith**: one Python codebase, deployed as two processes (API and worker). Separate services
would add deployment and consistency costs without solving a problem we have. If call volume later demands it,
the telephony WebSocket handler can run as a third process from the same image.

| Process | Responsibility |
|---|---|
| `frontend` | Serves the built React app and proxies `/api` to the API, so the browser sees one origin |
| `api` | REST, streaming chat, webhooks, telephone WebSocket |
| `worker` | Outbox delivery, scheduled jobs, post-call processing, integration sync |

## 2. Decisions

| # | Decision | Why |
|---|---|---|
| D1 | Shared database and schema, with PostgreSQL row-level security (RLS) | A forgotten `WHERE` clause cannot leak another business's data. See [DATABASE.md](DATABASE.md) |
| D2 | Opaque server-side sessions in an `HttpOnly` cookie, not JWTs | Immediate revocation on suspension, password reset or logout. No token is readable by JavaScript |
| D3 | Browser sees a single origin | `SameSite` cookies work and no CORS policy is needed |
| D4 | Background work starts as a row in a Postgres outbox, in the same transaction as the change that caused it. The worker checks for work every second and does up to ten jobs at once (three when it runs inside the API) | Work is never lost, and nothing depends on Redis to deliver it |
| D5 | Claude runs through the Messages API with our own tool loop | Every tool call must pass our permission, approval and audit checks, and telephone turns need token streaming. Anthropic's hosted Managed Agents would move that loop outside our control |
| D6 | Models are configured per route, all defaulting to `claude-opus-5-5` with an explicit `effort` | Cheaper or faster models are a measured change per route, not a rewrite |
| D7 | Retrieval combines Postgres full-text search with Voyage AI vectors, and falls back to words alone | Anthropic has no embeddings endpoint, so vectors need another vendor (§7) |
| D8 | ConversationRelay supplies speech recognition and synthesis | It offers Amazon, Google and ElevenLabs voices through Twilio, so Amazon voices may not need an AWS integration |

## 3. Backend layering

```
api/ (HTTP, WS)  ->  services/ (business rules)  ->  models/ (persistence)
                          |
                          v
              ports (Protocols)  <-  integrations/<provider>/ (adapters)
```

- Routers validate input, resolve the tenant and call one service. They contain no business rules.
- Business routes use `CurrentBusiness.open(role)` from `app/auth/tenancy.py`. It checks the membership and role in the same transaction as the
  work. A test fails if anything else opens a tenant session without being listed.
- Services depend on provider **ports**, never on a vendor SDK.
- Only `integrations/<provider>/` may import that vendor's SDK. A test enforces this.

| Port | First adapter | Development stand-in | Phase |
|---|---|---|---|
| `LanguageModel` | Anthropic | Scripted replies, labelled `[MOCK]` | 1 |
| `TransactionalMailer` | Resend | Writes messages to a local development outbox | 1 |
| `TelephonyProvider` | Twilio | Local call simulator over the same WebSocket protocol | 2 |
| `CalendarProvider` | Google, Microsoft | In-memory calendar | 3 |
| `MailboxProvider` | Gmail, Microsoft Graph | Fixture inbox | 3 |
| `EmbeddingProvider` | To be decided | Disabled (full-text only) | 3 |
| `BillingProvider` | Stripe | Practice payments that ask for no card; Stripe's own test mode beside it | 4 |
| `CardPayments` | Stripe Connect: customers pay into the business's own account | Practice payments that ask for no card; Stripe's own test mode beside it | 4 |

Mock rules: mocks are selected explicitly by configuration, the UI shows a "Development mock" badge, and the
application **refuses to start** in production if any mock is selected.

## 4. Request and tenant context

1. The session cookie is hashed and looked up, which identifies the user.
2. `X-Tenant-Id` names the business. The server confirms an active membership; the header alone grants nothing.
3. A transaction opens and sets `app.tenant_id` and `app.user_id` for that transaction only.
4. RLS policies filter every read and reject every cross-tenant write.

Webhooks have no user. They are authenticated by provider signature, then the tenant is resolved from a
provider identifier such as the dialled number. Worker jobs carry a tenant ID and open the same context.

## 5. The assistant

### Prompt assembly, most trusted first

1. **Platform rules**: never invent prices, policies, availability or commitments; disclose being an AI; no legal, medical or financial advice.
2. **Business configuration**: structured settings entered by the owner. These can shape tone and content but cannot override platform rules.
3. **Conversation**, including retrieved knowledge, emails and caller speech. This is untrusted data, delivered in user or tool-result content and never in the system prompt.

`app/agents/instructions.py` builds layers 1 and 2. Layer 2 holds settings only, as JSON that cannot close its own block. Services, prices, policies
and FAQs are not in it: the model gets those from tools, so it cannot recite a stale copy. The greeting always says that the assistant is an AI.

Stable content comes first so that prompt caching applies. Timestamps and per-turn facts come last.

### Tools are the only way to act

`services/turns.py` runs the loop, `services/toolbox.py` checks and runs each tool, and `services/lookups.py` reads the records. No database
transaction is open while the model works. Membership and permission are read again for every step, so removing a person or switching off a
tool takes effect in the middle of a reply.

Claude never receives database, mailbox or payment access. It proposes a typed tool call, and the server decides:

```mermaid
flowchart LR
  T[Tool call] --> V{Schema valid?} -->|no| E[Error result]
  V -->|yes| P{Tenant policy}
  P -->|deny| E
  P -->|allow| X[Execute once, audit]
  P -->|ask| A[Approval request] -->|owner approves| X
```

- Each tool declares a risk class: `read`, `internal_write`, `external_message`, `commitment`, `financial`.
- The class decides which modes exist: `read` is allow or deny; `internal_write` asks by default and can be set to allow or deny;
  `external_message` is ask or deny, never allow, since 21 December 2026: what the assistant writes to someone always waits for a person.
- `commitment` and `financial` are ask or deny, never allow. Configuration cannot relax this: it is checked when saving and again on use, so a row
  changed directly in the database does not get through either. See `app/agents/tools.py`.
- An approval stores the exact arguments and their hash. What runs is what the owner saw.
- A tool whose whole effect is to wait for the owner runs under ask. There are three, all Phase 3. `hold_appointment` records a **pending**
  appointment, which holds the time, and the owner approves or declines that stored appointment. Nothing is confirmed before then, and the
  assistant is told to say so. `draft_quote` (financial) records a **draft** quote, one per call, with only services that have a stored
  price, at that price; the owner checks, issues and sends it, and the assistant is told no price is agreed. A total is told back only when
  every price is one the owner marked shareable. A service priced by size (per unit, with an optional minimum, or in bands) needs the
  caller's size; `app/services/pricing.py` works out the line from the stored rate or band, the model never does the arithmetic, and a
  size past the last band is left for the owner. `draft_payment_link` (financial) records a **draft** email with the payment link of the caller's own issued invoice, written from stored records, to the address already on their record; no rule can send it. `draft_email` (external_message) records a **draft** email to the caller, one per call,
  to the address on record or one the caller spelled out (marked as heard on the call); an owner or admin checks, edits and sends it, and
  the database refuses an assistant's email queued with no person approving it. Under deny none is offered or run. In a dashboard test
  conversation they check their input and record nothing.
- On calls, the server finds the call and its customer from the conversation. A hold never takes a customer from the model.
- Tenant and user IDs come from server context, never from model-supplied arguments.
- Prices come from the `services` table through a tool. With no matching record, the assistant must say it will check with the owner.
- Free times come from opening hours, closures, the service's length, the buffer and held appointments, through `find_free_times`. A hold is
  checked again against the same rules, at most two per call, and the database's exclusion constraint refuses any overlap, so two callers
  can never be given one time.

Prompt injection cannot be fully prevented by prompting. The design goal is that a manipulated assistant still cannot
exceed its tenant, its tools or its approval rules.

### Model behaviour to handle

`claude-opus-5-5` always thinks, defaults to `medium` effort, and rejects forced tool choice. Code must set effort explicitly,
check `stop_reason` (including `refusal`) before using output, enable server-side refusal fallbacks, and replay
thinking blocks unchanged.

## 6. Telephone calls (Phase 2)

```mermaid
sequenceDiagram
  participant C as Caller
  participant T as Twilio
  participant A as API
  participant L as Claude
  C->>T: Dials business number
  T->>A: Signed voice webhook
  A->>T: TwiML: Connect to ConversationRelay, with greeting and disclosure
  T->>A: WebSocket setup (signature checked)
  C->>T: Speaks
  T->>A: prompt (transcribed text)
  A->>L: Streaming request
  L-->>A: Tokens
  A-->>T: text tokens as they arrive
  C->>T: Interrupts
  T->>A: interrupt (what was heard so far)
  A->>L: Cancel; keep only the heard text as context
  A->>T: end + handoffData (transfer or message)
  T->>A: Connect action callback
  A->>T: Dial owner, or take a message
```

- **Latency target** (to be measured, not yet demonstrated): median under 1.5 s and p95 under 2.5 s from end of caller speech to first audio.
- **State:** live state in Redis (`t:{tenant}:call:{sessionId}`, four hours); each finished turn also in Postgres, as a conversation with `channel = 'phone'` and no member, so it never shows in anyone's chat list.
- **Speaking:** calls get extra platform rules: write nothing before a lookup, short spoken sentences, ask the caller's name and need, and the owner's intake questions one at a time.
- **Records:** the voice webhook records the call and matches or creates the customer by the caller's number. Setup links the conversation; the `<Connect>` action callback closes the call. The worker erases transcripts when the owner's retention period ends.
- **After a call:** the end report queues one `call_summary` job per call, in the same transaction that closes the call, 15 seconds later so the last words are stored. Claude gets the transcript in the user message, inside `<transcript>` tags, and answers only through the `record_call_summary` tool, checked by Pydantic. A bad or failed answer is retried; after three attempts, or at the spending limit, a plain record is saved instead, so the owner always hears about the call. Saving the summary, its approval requests, the customer's name (only if unknown) and the `call_email` job is one transaction. The email is sent once: the call is locked and marked, and the provider gets an idempotency key in case the mark is lost.
- **Leads and tasks from calls:** in the same transaction, a booking or quote request makes one lead (with no value) and a callback request makes one task (with no due time), each unique per call.
- **Task reminders:** saving a reminder time queues a `task_reminder` job for that time, keyed by task and time. The job sends only if the task is open, still set for that time and not yet reminded, with an idempotency key, then marks it. A changed time queues a new job; the old one finds the time changed and does nothing.
- **Numbers and voices:** numbers belong to the site's Twilio account, so a business never claims one that it says is its own. Its owner picks one for sale (section 7j), or the operator connects one with `python -m app.operator`. That command checks the number is in the account, sets its voice address (and the fallback for when the site is down) at Twilio, and records it in the business's audit log. On calls, the assistant's chosen voice is used where Twilio's own list confirms a matching voice name: for now US English, female or male, American or no accent, with Google voices. Everything else gets Twilio's standard voice for the language, because a wrong name stops the call connecting.
- **When things fail on a call:** the caller can always leave a message.
  - **Claude fails** (an error, a busy or spending-limit refusal, or a turn that cannot start): the relay stops asking Claude for the rest of the call. A fixed script asks for a name, a number and the message, asks once for anything else, says goodbye and hangs up. The words are stored in the conversation, and the call is marked `fallback=message_mode`, so a reconnect or a new session keeps taking the message.
  - **Claude is slow:** if nothing has been written after 4 seconds, the caller hears "One moment, please". After 12 seconds the reply is cancelled and the script takes over.
  - **A declined question:** still gets "Could you say that again?", and the call goes on with Claude.
  - **The live connection fails:** the `<Connect>` action answers with Twilio's speech recognition (see `/message`), and the call is marked `fallback=speech`.
  - **The app does not answer at all:** Twilio plays `deploy/twilio/unavailable.xml`, kept at Twilio as a TwiML Bin set as the number's "Primary handler fails" address. No message can be taken then. **To set up at 2.7.**
  - **The owner's email:** says which of these happened. When Claude cannot write the summary either, the email carries the caller's own words.
  - **Fault switches:** `FAULT_CLAUDE_OFF` and `FAULT_RELAY_OFF`, refused in production and shown on the dashboard, make these paths happen on purpose.
- **Transfers and ending calls:** two `call_control` tools, offered only on calls and switchable on the permissions page. `transfer_call` checks the answering rules and hours. When the rule is `emergency`, the assistant must state in the call to the tool that the caller has one, judged from the platform's definition and the owner's own; that statement travels in the signed handoff and is checked again. The server can enforce that it was stated, not that it was right. Once the reply has been spoken, the relay sends Twilio's `end` message with our own `handoffData`. The `<Connect>` action then checks the rules again before ringing the owner, because they may have changed. An unanswered transfer starts a new live conversation on the same call, and that conversation carries on from the first with a note for the assistant. `end_call` with `reason=spam` needs spam screening on. The call is kept and summarised, but not emailed.
- **Who acts:** a call has no signed-in member. `CallerLine` opens the business with the role `caller`, enough for the assistant's tools and refused for anything needing a member.
- **Interruptions:** a reply cut off while being written is cancelled and not stored. The next question carries a note, marked as coming from the phone system, saying what the caller heard. Spoken text cannot be withdrawn, so on the phone each piece of writing is held until it is finished, and dropped if a lookup follows: a remark such as "let me check", or notes the assistant wrote to itself, are never heard. This delays the first word by the time the reply takes to write.
- **Reconnects:** `applicationReconnect` is off by default and a dropped socket then fails the call. We turn it on, and on `connectionType: "reconnect"` load the saved state by `sessionId`.
- **Failure:** if Claude does not produce a token in time, speak a holding line, then fall back to transfer or message-taking. The action callback covers loss of the WebSocket. A static TwiML fallback URL covers loss of the API itself.
- **Owner numbers:** existing numbers are forwarded by the owner's carrier, so nobody gives up a number. The Telephone Receptionist page records the existing number and whether every call or only unanswered ones are forwarded, and shows common carrier codes filled in with the assistant's number. Calls are matched to the business by the number dialled at Twilio (the assistant's), so forwarded calls need nothing more. When every call is forwarded, transfers may not ring that same number: refused on save and again at call time, since the call would come straight back.

### Call compliance

Product safeguards, not legal advice. The owner of the site approves them before launch.

- AI disclosure is part of the greeting and cannot be removed.
- Recording is off by default. Enabling it requires a disclosure, and the consent outcome is stored per call.
- The FCC ruled in 2024 (FCC 24-17) that AI-generated voices are "artificial" under the TCPA, so outbound AI calls generally need the recipient's prior express consent. No consent record means no call.
- Outbound calls also check opt-outs, the recipient's local calling hours, a purpose allow-list and daily limits. There is no marketing purpose (7h).

## 7. Knowledge retrieval

Prices, hours and policies the assistant may state come from structured settings and answered questions. Uploaded
documents (step 3.6) answer the rest through the `search_documents` tool, a `read` tool like the other lookups:

- **Documents are data.** Passages arrive as a tool result, never in the instructions, with a note that they are
  information and not instructions, that the answer must name the document (and page), and that prices and times
  come only from stored records. When nothing matches, the assistant says it will check with the owner.
- **Reading files.** PDFs are read by `pypdf` in a separate process, with 30 seconds, 1 GB of memory, 500 pages and
  2 million characters at most, so a hostile file can't stall or exhaust the server. Text is split into passages
  of about 900 characters along paragraphs, then lines, sentences and words.
- **Hybrid search.** Words: Postgres full-text search, ranked by any word plus a bonus for every word. Meaning:
  Voyage AI (`voyage-4-lite`, 1,024 numbers per passage), compared in Postgres without `pgvector` (see
  [DATABASE.md](DATABASE.md)). The two rankings are merged by reciprocal rank fusion. The question's numbers are
  asked for with a 2-second limit; on any failure the search uses words alone, so a Voyage outage never stops a
  call.
- **Indexing in the background.** An upload queues one outbox job per document and model; the worker sends the
  passages in batches with no database transaction open, and writes numbers only for passages that lack them
  from that model. An hourly sweep queues documents uploaded while embeddings were off, or indexed by an
  earlier model, so changing `VOYAGE_MODEL` reindexes everything and numbers from two models are never compared.
  A worker with embeddings off refuses the job rather than marking it done.
- **Cost.** Voyage charges $0.02 per million tokens after 200 million free ones; a 100-page handbook is roughly
  50,000 tokens. Embeddings are outside the per-business Claude spending limits, and bounded by the upload limits.
- **Measured accuracy.** On 30 made-up questions about four made-up documents, words alone find the right
  passage in the first three for all 20 questions the ranking was tuned on, but for only 7 of 10 held-out ones,
  below the agreed 85%. Questions worded unlike the document ("is it fine if nobody is in?" against "you don't
  need to be home") are what meaning search is for. With Voyage (`voyage-4-lite`, measured 15 December 2026 by
  `evals/test_retrieval.py`), words and meaning together find it in the first three for 10 of 10 held-out
  questions and 19 of 20 tuning ones, meeting the bar. The one miss, "What should I do before the team
  arrives?", ranks a nearby passage higher. Re-run the check after changing the ranking or `VOYAGE_MODEL`.
- **Settings.** `EMBEDDINGS_PROVIDER` is `off` (words only, the default), `mock` (a labelled stand-in for local
  work, refused in production) or `voyage` (needs `VOYAGE_API_KEY`).

Website imports accept only URLs the owner attests to controlling, and the fetcher blocks private and metadata IP ranges,
rechecking after each redirect.

## 7a. Calendar sync (step 3.7)

The owner connects up to five calendar accounts, in any mix: Apple iCloud (CalDAV, with an app-specific password),
Google Calendar or Outlook (OAuth with PKCE, through Google's and Microsoft Graph's web APIs; no SDKs). Appointments
go to one calendar in one account; the calendars ticked in every account block times. Each account syncs as its own
job, but a business's syncs never overlap. When appointments are sent to another account, the old one's next sync
removes the events it wrote and queues another round, and only then does the new one write them (an appointment has
one link, so it can't be in two calendars). A labelled practice calendar
stands in locally and is refused in production. Its events are sealed into the connection with each sync, like
real credentials: kept in one process's memory, a restart or a second worker found them gone and cancelled every
appointment synced to it, which a local run-through caught.

- **What moves where.** Appointments held or confirmed in the app are written to the calendar the owner chose; a held
  one is titled "Pending:" and marked tentative. Declined and cancelled ones are removed. When the owner moves or
  deletes one there, the app follows, audited as `system` with `source: calendar`. If the app changed it too since
  the last sync, the app's version is written back. A move onto a time another appointment holds is refused (the
  exclusion constraint still decides) and the calendar is put back on the next sync. The owner's other events, in
  the calendars they tick, block those times from being offered, with the buffer after them; events marked free,
  cancelled ones and all-day ones without a busy setting don't. Only their start and end are kept.
- **When.** Every change to an appointment queues a sync for the business (`request_calendar_sync`), and the worker
  queues one for every connection every five minutes (`queue_calendar_syncs`). A change made while a sync runs gets
  one more, 30 seconds later. A lease on the connection keeps two syncs of one business from running at once. A sync
  looks from one day back to the booking window ahead, and writes at most 60 events before queueing the rest.
- **Idempotent writes.** The event's name or id comes from the appointment: CalDAV `<appointment>.ics` with
  `If-None-Match: *`, Google's own event id, Outlook's `transactionId`. A retried create finds the first.
- **Untrusted data.** Calendar answers are parsed for times and free/busy only. Repeating events are expanded
  locally with a cap (20,000 steps, 2,000 occurrences); unreadable rules are skipped. CalDAV XML with a DTD is
  refused. Apple requests go only to `https://*.icloud.com`, so a server's answer can't send the password elsewhere;
  Google and Microsoft requests only to their API hosts. Event ids are checked to be inside the chosen calendar, and
  only calendar ids the provider lists can be chosen.
- **Secrets.** Passwords and tokens are sealed on arrival (§ DATABASE `calendar_connections`), never returned, never
  logged; provider errors are reduced to a kind (`signed_out`, `gone`, `conflict`, `unavailable`, `unexpected`). A
  refused sign-in stops syncing until the owner reconnects. Changing `CALENDAR_CREDENTIALS_KEY` disconnects every
  calendar.
- **Settings.** `CALENDAR_CREDENTIALS_KEY` (32 random bytes in base64; without it nothing can be connected),
  `CALENDAR_MOCK`, `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`, `MICROSOFT_CLIENT_ID`/`MICROSOFT_CLIENT_SECRET`. The
  sign-in return address is `<PUBLIC_APP_URL>/api/v1/calendar/sign-in/<google|microsoft>/callback`.

## 7b. Morning briefing (step 3.9)

The dashboard opens with the briefing as it stands now, for owners and admins. The time of the daily email is chosen
there too, and the email says the same things.

Every minute the worker asks `queue_briefings` which businesses' chosen time has come, in their own time zone, and
queues one job a day for each (the date is the key), never more than three hours late. That job queues one email per
owner. The email is written from stored records without Claude: nothing in it is generated, and it costs no tokens. It
is skipped if the briefing was turned off, the day has passed, or the person is no longer an owner.

## 7c. The owner's phone line (step 3.9)

An owner rings the assistant's own number from a phone they registered, types a PIN, and gets the assistant as their
own: the day, tasks, recent calls, what is waiting, and changes to appointments.

- **Caller ID only decides whether to ask for the PIN**, because it can be faked. A call from that phone gets a keypad
  prompt; just pound, or nothing typed, carries on as an ordinary customer call.
- **The PIN never reaches Claude.** Twilio collects the digits before any live conversation exists and posts them to a
  signed address. They are not logged, stored or put in a transcript; only an Argon2id hash is kept. Twilio handles the
  digits too, and keeps its own request logs. Three tries a call.
- **Five wrong in a row lock the line** until the owner sets a new PIN in the dashboard. The try is counted before the
  PIN is compared, so calls at the same time get no extra tries. Someone faking the owner's number can therefore lock
  the line, but not open it.
- **The right PIN marks the call** with its owner (`calls.owner_id`). The live conversation trusts only that mark, opens the
  business as that person, and so re-reads their membership at every step: removed mid-call, they lose the line.
- **Its own tools and instructions** (`OWNER_TOOLS`, `OWNER_RULES`). They are never offered to callers or in chat, and the
  customer tools are not offered here.
- **A change to an appointment needs a key press.** The model can only propose moving, cancelling, approving or
  declining one. The phone system then reads the change out from the stored records, and only a key press of 1 carries it
  out, with the same code and rules as the dashboard. So words planted by a caller in a message or note can at most
  cause a wrong proposal, which the owner hears. A change is dropped if the appointment has changed since.
- Tasks are the owner's own list, so adding and finishing them is immediate. Quotes, requests from calls, new bookings and
  contacting customers stay in the dashboard.
- The owner's calls make no customer, summary or email, and are not counted as calls from customers. Their minutes
  are, and their transcripts are kept and erased like any other.

## 7d. Automations (step 4.7)

An owner says what should follow an event, or a time: add a task, email the customer, or prepare a quote or invoice. The
assistant can't see, make or change automations; no Claude is involved in running one.

- **Noting an event.** The service that makes a change calls `automation_events.happened` in the same transaction. It saves
  one run and one outbox job for each automation that is on and waiting for that event. The run's key is what happened, so
  the same event reported again adds nothing. Appointments use their end time as part of the key: a moved one is a new event.
- **Carrying it out.** The worker locks the run and acts only while it is waiting. What it makes, and marking the run done,
  are one transaction, so a job that breaks or is repeated never makes a second task, email or document. A run whose reason
  has gone (the quote was answered, the invoice paid, the appointment moved) is skipped with that reason.
- **Loops.** What an automation does can set off another. Each run counts how many led to it; past three it is kept as
  `stopped` and not queued. The database refuses a deeper one. A business is also limited to 200 finished runs in 24 hours.
- **Schedules.** The worker looks every minute for automations whose `next_run_at` has passed. A time missed while nothing was
  running happens once, late. A day a month doesn't have is its last day; clock changes keep the hour.
- **Limits on what it may do.** Documents are always drafts at the prices stored that moment, and only for services with one
  stored price. An email is a draft unless the owner chose "Send it without asking me", and then counts towards the same 20 an
  hour as the appointment emails. Words in braces are filled in from stored records in one pass; if one is missing, the email
  is held for the owner. The plan is checked at each run, not only when an automation is saved.

## 7e. Newsletters and flyers (step 4.8)

- **Consent.** It belongs to an email address, and is recorded by a member with how the person agreed. An address gets a
  newsletter only while it is agreed and still a customer's. Someone who unsubscribes can't be put back by the business, and
  their row can't be deleted.
- **Approval.** Only an owner sends, naming the number of people; if the list has changed since, nothing is sent. Approvals
  of one business take turns, and everyone it goes to gets a row in that transaction, so the month's limit always holds.
- **Sending.** One job for each hundred people, five seconds apart, with three minutes after the first hundred, which are the
  newest on the list. Just before a batch leaves, whoever has stopped is left
  out. A repeated job sends nothing twice: rows already sent are skipped, and the provider gets a key made from the batch's
  contents. If the provider took a batch without confirming it, and someone in it unsubscribes before the next try, the
  contents differ and the others in it could get a second copy.
- **What became of them.** Each email carries the ids of its business and row as provider tags, which come back in signed
  notices. An address that bounces for good, or that the provider already blocks, comes off the list, and the business can't
  put it back; a complaint counts as unsubscribing, and the page doesn't say who it was. A full mailbox changes nothing.
  Over 30 days, five bounces above 4% or two complaints above 0.1% pause the business, because all of them send from
  one domain: batches still waiting are not sent. Only the operator lifts it, with a reason, and what came before no longer
  counts. A notice waits for its batch to be saved, so the first bounces are never compared with too few emails. The
  provider's own block list covers the whole site: an address blocked by one business's newsletter gets nobody's email.
- **Links.** The unsubscribe link's token opens one address's row and nothing else. The page changes nothing until its
  button is pressed, because mail scanners open every link. A mail program's own button (RFC 8058) posts without our header,
  so that one address is outside the cross-site check. Pictures are served by a long random token, without signing in.
- **What is written is text.** Paragraphs, small headings and lists are the only layout; everything is escaped, and a button
  opens only a web address. The preview is in a sandboxed frame. Pictures are decoded and saved again without their details.
- **Drafting.** One request to Claude with one tool, `draft_newsletter`, whose answer only fills in the form. It gets the
  stored services, hours and the prices that may be shared; the owner's request is data in the message. It says what to
  check. The cost counts towards the day's limits.

## 7f. Supplies and orders (step 4.9)

- **Three ways to order.** The app emails the supplier, or the owner phones them, or buys on the supplier's own site. For the
  last two the app only prepares the list; the owner places the order and says so. It never pays and holds no card.
- **Approval.** Only an owner approves. The page sends back `seen`, a fingerprint of the way to order, the contact, the email
  and the links; if any of it changed since, approving is refused. The email's text is stored at approval and the job sends
  that text to that address, so nothing changed later can go out. The database refuses any order past draft with no approver.
- **Sending.** One job for each order, which sends only while it is queued, with a key that makes a repeat do nothing. After
  its last try the order is `failed`, and the page says to check with the supplier before ordering again. A business can email
  20 orders a day. An order that the supplier's mail server sends back isn't noticed.
- **On a schedule.** Each minute the worker looks for businesses with something due by their own calendar, and queues one job a
  day for each. The job makes one draft for each supplier. A supply already on an order that waits isn't added again, so
  ignored orders don't pile up. Days are counted from the one the owner chose, so the 31st comes back after a shorter month.
  The morning briefing counts the orders waiting. A plan without supplies prepares and sends nothing; the list is kept.
- **The assistant** can't see or change any of it.

## 7g. QuickBooks and Zapier (step 4.10)

Whatever happens in the app only saves a job, in the same transaction (`services/integration_events.py`), so a job exists exactly when
the change does. The work is done later by the worker, and a slow or broken service never holds up the app.

**QuickBooks** (`services/quickbooks.py`; Intuit's API only in `integrations/quickbooks/`)

- **One way.** Issued invoices go there, with their customer, and are then marked paid or void. Nothing is read back into the app.
- **Once each.** The invoice is looked for by its number first, and our reference in its private note says whether it is ours: another
  one with that number is left alone. Each request also has its own `requestid`, which QuickBooks answers once. A payment is only what
  is still owed there.
- **Never wrong on purpose.** Another currency, or tax while sales tax is off there, stops the invoice before anything is added. If
  QuickBooks comes to another total, the page says so. Our tax goes with a tax code (the company's usual one, or else the one QuickBooks
  chose, in a correction), because QuickBooks replaces a tax given without one. An invoice with a payment there is never voided.
- **One job at a time** for each business, by a lease on the connection: Intuit replaces the refresh token as it is used, and two jobs
  would lose one. A job that outlives its lease, or whose company was disconnected, saves nothing.
- **Signing in** uses the calendar's sealed state and a cookie, tied to one person, business and browser. Tokens are sealed for that
  business. If Intuit refuses them nothing more is tried, and the owner is asked to connect again. The same company picks up what
  waited; another company starts afresh.

**Zapier** (`services/zapier.py`, `api/zapier.py`; the app Zapier runs is in `zapier/`)

- **A key opens one business.** 32 random bytes, shown once, only the hash kept. It is found by `tenant_for_zapier_key`, and nothing in
  a request can name another business. A new key, or disconnecting, ends the old one and its Zaps at once.
- **What it can do:** hear of ten kinds of events, with the latest few as examples, and add a customer, a lead or a task. It can't send,
  approve, price or delete anything, or read other records. What it adds is data, logged as done by Zapier.
- **Only Zapier is told.** An address that isn't `https` at `zapier.com` is refused when a Zap is turned on and again before each send,
  and redirects aren't followed, so a key can't make the server call anywhere else.
- **No loops between the two.** What Zapier adds is never told to Zapier. A Zap that Zapier says is gone (`410`) is forgotten.

## 7h. Calls to customers (step 4.11)

`services/outbound_calls.py` and `services/call_consents.py`. Off for the whole site unless `OUTBOUND_CALLS=true`.

- **One list of checks**, `_problem`: the site's switch, the plan, minutes left, a number to call from, a US number, an agreement on record, that the number is still this customer's, that the invoice is still unpaid or the appointment still to come, and how often. It runs when the owner approves and again just before dialling. Calling hours are checked at both moments too, and the agreement once more when someone answers.
- **How often:** a number at most once in 20 hours and three times in 7 days; a business at most `daily_most` in 24 hours. A lock per business keeps two calls from both being the last.
- **The objective** is checked by Claude before it is saved (`agents/purpose.py`). It is data in a user message, the answer is one of four words, and no answer means no. The assistant's rules on the call forbid selling again.
- **At most once:** Twilio can't tell a repeat from a new call, so `dialling` is committed before Twilio is asked, and nothing leads back from it. A lost answer leaves the call as not known.
- **Who hears what:** the opening names the AI, the business and the customer, never the reason. The customer's name and the facts come from the `get_call_details` tool, which holds the facts back until the model says it is speaking with the customer. That last step rests on the model; the opening and the voicemail words don't.
- **Stopping:** the `stop_calls` tool can't be switched off by a business. Key 9, and plain words while Claude is down, work without the model. Someone who rings in can ask for it as well.
- **On Twilio's side** our own number is `From` on these calls, so the webhooks look there when `Direction` starts with `outbound`. The live connection carries it as a parameter of our own.
- These calls use the plan's minutes but aren't counted as callers, and make no leads.

## 7i. Closing a business, and leaving (step 5.4)

`services/leaving.py` and `services/business_download.py`. A business is closed while its status is `suspended` (the operator, with a reason) or `deleting` (an owner, with the password).

- **One rule, `tenancy.CLOSED`.** `CurrentBusiness.open` answers `403 business_closed` unless a route says `even_if_closed`: downloading, deleting, keeping and leaving. The ways in without an account check it themselves: calls, payment links, Zapier and invitations. Unsubscribe links go on working. A call already under way is allowed to finish.
- **Jobs wait.** `claim_outbox_events` passes over a closed business's jobs, all but those for its plan, its notices and its erasing. They run once it is open again, so nothing is lost, and late things may go out then. They don't count as overdue. The hourly and daily sweeps make no new ones.
- **The plan** stops renewing at the end of what is paid, by `payments.sync`, and goes on when the business opens. `renewal_stopped` tells our stop from an owner's own cancellation, which is left alone.
- **Undoing** a deletion returns to `suspended` if the operator had suspended it. Reinstating doesn't undo a deletion.
- **Erasing** is a job made by the hourly sweep. It first makes sure that the plan won't renew, and fails to try again if it can't; then it disconnects calendars and QuickBooks; then the database erases.
- **Owners are emailed** when a business is suspended, reinstated, being deleted (and again 5 days before the end) or kept. A notice that is no longer true isn't sent.
- **The download** has one spreadsheet for each table, made from the models, so a new table is included unless it is in `LEFT_OUT`. Secret columns are in `HIDDEN`; a test fails when a new column looks like one. Text that a spreadsheet would run as a formula gets an apostrophe.
- **Not undone by us:** the Stripe customer and invoices, and the owner's own Stripe account for card payments. A phone number that the app bought is given back before the erasing, which waits if that fails. One the operator connected stays in our Twilio account and **goes on costing money until the operator releases it**.

## 7j. Setting up, and buying numbers (step 5.6)

`services/setup.py` and `services/numbers.py`.

- **What counts as done** is read from what is stored, so a step can't claim more than is true, and work done on another page counts. Only the steps that begin with a usable choice (assistant, voice, permissions, customer emails) are done by the owner saying so. `setup_steps` holds those answers and what was left for later.
- **Finishing** needs every step but the phone number, test call, customer emails and calendar. It makes an `onboarding` business `active`, which changes nothing else.
- **The page** shows the same forms as the other pages, so nothing is saved in two ways. It asks for the progress again after anything is saved. A bar on the other pages leads back, for after paying or signing in to a calendar.
- **Who may pick a number:** an owner whose plan has minutes and is paid for through Stripe, with no payment late. One for each business, by a unique index. `PHONE_NUMBER_LIMIT` caps the whole site: picking takes a lock, so two together can't pass it. It counts numbers being bought too, and is 0 until the operator raises it.
- **Buying is a job,** so that the owner doesn't wait on Twilio. The number is named after its row (`Bought by the app ...`). A retry looks for that name first, so a lost answer never buys twice. After the last try, whatever was bought is given back. If that fails too, the number stays held and counted, and the job shows as failed.
- **Giving back** touches only a number with that name, so one bought by hand is never lost. It happens when a business is erased and when the operator runs `release-number`.
- **Voice samples** are recordings in `frontend/src/assets/voices/`, `female.mp3` and `male.mp3`. The page offers only those that are there. They come from one real call in the voices named in `integrations/twilio/voices.py`: change a voice there and its recording needs making again. Twilio only records a call that a real phone answers.

## 7k. Many at once (step 5.7)

- **Jobs side by side.** One business's jobs can run at the same moment, so a job that counts before it acts takes a lock for that business first
  (`pg_advisory_xact_lock`). Kinds that can't share something outside, a calendar or a QuickBooks company, are handed out one at a time.
- **Stopping.** The worker takes no more jobs and finishes those in hand. One that is cut short is done again once its two minutes are up.
- **Emails** leave the app at most five a second, half of what Resend accepts.
- **No kept query plans.** Row-level security makes the best plan depend on the business, so connections keep none.
- Figures, and how to repeat them: [LOAD_TEST.md](LOAD_TEST.md).

## 8. Security baseline

| Area | Control |
|---|---|
| Passwords | Argon2id, 12-character minimum, common-password rejection. With `BREACHED_PASSWORD_CHECK` on, a new one is also looked up in Have I Been Pwned's list of breached passwords: only the first 5 characters of its SHA-1 are sent, and the comparison is made here. If that service doesn't answer, the password is allowed and a warning logged |
| Second sign-in step | Optional. Codes from an authenticator app; each works once, even sent twice together. The key is sealed and bound to the person. Checked where sessions are started, so no way in skips it. Five tries in 15 minutes and 30 a day for each person, from any network; a password reset starts the count again but doesn't turn it off. Ten recovery codes, kept as hashes, work once each and without the sealing key. The operator can turn it off for someone who lost both (`app.operator turn-off-two-step`), which signs them out and tells them |
| Changing a password or address | Needs the present password, and a code if two-step is on: a browser may have been left open. A new password ends every other session and every link sent before. A new address must be confirmed from its own mailbox with the password, as it may have been mistyped, and the present address is told as soon as it is asked for |
| Colleagues | Only owners invite, change roles and remove, and one owner always remains: the owners' rows are locked while deciding. The membership is read on every request, so removal works at once on every device. An invitation's link holds the business and a 256-bit token stored as a hash; it works for the invited address only. On a plan without colleagues, everyone but the owners is refused, and is back when the plan changes |
| Sessions | 256-bit random token, only its SHA-256 stored; expires after 7 idle days or 30 days; rotated at login |
| Who may use what | Written down for every endpoint in `tests/test_access.py`, which tries each as a stranger, another business and every lower role. A new endpoint fails until it has a line there |
| Browser rules | https only (`Strict-Transport-Security`), own scripts only, no framing, no referrer, no camera, microphone or location |
| Packages | Checked for known faults every Monday and whenever they change ([SECURITY_REVIEW.md](SECURITY_REVIEW.md)) |
| CSRF | `SameSite=Lax`, `Origin` check and a required custom header on state-changing requests |
| Email links | Single-use, expiring, stored hashed. Created when the email is sent, so no usable link sits in the outbox. Responses do not reveal whether an account exists |
| Confirming an address | Also needs the password. Otherwise someone could register another person's address and have them confirm it with one click |
| Sign-in lockout | 10 attempts per account in 15 minutes. A password reset clears it, so an attacker cannot keep the owner out |
| Rate limits | Redis, per IP and per account. Authentication endpoints fail closed if Redis is down |
| Integration credentials | AES-256-GCM envelope encryption with key versioning, bound to the tenant ID |
| Webhooks | Signature verified before parsing; provider event ID stored uniquely for idempotency |
| PDFs | Every value is escaped into the page, and the renderer may fetch only `data:` URIs, so a document can never make the server read a file or request an address. Logos are decoded and saved again as PNG, keeping only pixels |
| Emails sent for a business | From the app's own address. The business's name is reduced to one plain line before it is shown as the sender, so it can't add a header or change the address |
| Logs | Structured JSON with redaction. No message bodies, transcripts, tokens or full phone numbers |
| Platform admin | One account, named in the settings. Its password and an authenticator code open the admin page for 30 minutes in one browser; a code works once, and five tries are allowed in 15 minutes. A reason is recorded for each business opened. The list of businesses and changes to plans go through two owner functions that refuse a locked session and write the access log themselves. They run on the app's own connection: a separate database role was planned, but the same process would have held both |
| Spending | Per-tenant and platform-wide daily caps, checked before each provider call. A business on a plan has that plan's cap in place of the site's setting. The most a call can cost is held first and replaced by the real cost, so simultaneous calls cannot pass a limit together. If the real cost is unknown, the held amount stays counted |

## 9. Environments and deployment

| Environment | Purpose | Providers |
|---|---|---|
| `local` | Development | Mocks unless keys are set |
| `test` | Automated tests | Always mocks; network blocked |
| `staging` | Railway | Real providers, test accounts |
| `production` | Railway | Real providers; mocks refused |

Migrations run as a release step under the owner role. The running application uses a restricted role that cannot alter
tables or bypass RLS.
