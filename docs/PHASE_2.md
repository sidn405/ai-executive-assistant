# Phase 2 Implementation Plan: AI Telephone Receptionist

**Outcome:** a caller rings the business's number and reaches the assistant. It greets them, says it is an AI, answers from saved
records, takes their details and a message, and can transfer them to the owner. The owner gets a summary by email and sees the call
and the new customer record in the dashboard.

**Not in Phase 2:** outbound calls (Phase 4), text messages (need 10DLC registration, see below), call recording, calendars and
booking (Phase 3). Recording stays off; the switch for it, with its disclosure and consent tracking, comes when recording does.

## Decisions

| Decision | Choice | Why |
|---|---|---|
| Phone service | Twilio, with ConversationRelay for speech (D8) | The owner already has an account. Twilio does speech-to-text and text-to-speech, so no voice vendor is added |
| Where Twilio sends calls during development | The Railway test site, which is already public | No tunnel vendor is needed. On this Mac, a labelled call simulator speaks ConversationRelay's messages to the API |
| Owner notifications | Email through Resend | Texts need 10DLC registration first. Registering can start now; it is not needed for Phase 2 |
| Python packages | `twilio`, only inside `app/integrations/twilio/`; `websockets` | Official SDK, for signature checks and call instructions (approved). `websockets` lets the web server accept the live connection at all |
| Model for calls | Start with `claude-opus-5-5` at `low` effort, then measure | Opus 5.5 always thinks, which may miss the latency target. If it does, the measured alternative is `claude-sonnet-5-5`, which can turn thinking off. That is your decision, with numbers |
| Owner's existing number | The owner's carrier forwards it to the Twilio number | Nobody gives up a number |

## What you do yourself

Nothing here is done by me: these are accepting terms, spending, or handling secrets.

1. **Accept Twilio's AI/ML Features Addendum** in the Twilio Console. ConversationRelay does not work without it.
2. **Put the Twilio credentials in Railway** as variables when step 2.7 asks for them, and in `backend/.env` for this Mac. Never in chat.
   A restricted API key is preferred over the main auth token.
3. **Approve buying one local number** (about $1.15 a month) at step 2.7. I will ask first and you can buy it yourself.
4. **Approve real test calls** at step 2.7: calls to the Twilio number, and transfers that ring your own phone.

## Costs during Phase 2

From [COSTS.md](COSTS.md), checked 12 December 2026.

| Item | Estimate |
|---|---|
| One local number | $1.15 a month |
| A call minute: voice $0.0085, ConversationRelay $0.07, Claude about $0.037 | About $0.12 |
| Testing at step 2.7: about 30 minutes of calls, including 50 measured turns | About $4 |
| Transfers to your phone: outbound leg $0.014 a minute | Pennies |
| **Phase 2 total** | **Under $10**, plus the number each month while it is kept |

The existing spending limits for Claude ($1 per business and $5 for the site each day) still apply to calls.
Text messages, if you want them later: 10DLC sole-proprietor registration is about $19 once, then $2 a month.

## Progress

| Step | State |
|---|---|
| 2.1 | Complete. `twilio` 9.14 added. Tested with the labelled mock, which signs with a key made up at start-up, so the real Twilio cannot reach it. Five deliberate faults were each caught. Numbers can only be assigned in the database until step 2.7 adds the settings page |
| 2.7 | In progress. Built: the business's number under Settings > Calls, the audited operator command that connects a number and points it at the site, and the chosen voice on calls where Twilio confirms its name (US English only so far; other accents, Spanish and the speed use Twilio's standard voice). A playable preview in the dashboard would need audio from a speech vendor, so for now the way to hear the voice is to call the number. Nine deliberate faults were each caught, one only after a test was added. The number is connected to the demo business on the live site, and the first real call worked: the greeting, prices and hours from the records, message-taking, and the summary email about 20 seconds after hanging up. Each reply now logs its timing, with figures only (`call_reply_timing`); `railway logs --service app \| scripts/reply-timings.py` sums them up. These figures cover our side only: Twilio's time to notice the caller stopped and to speak our words comes on top. Next: the 50 measured turns, transfers and the fault switch on real calls |
| 2.8 | Built. Call History (with summary, transcript and decisions), Customers, Messages (decisions waiting and messages from callers) and Telephone Receptionist pages, for owners and admins only; the dashboard counts today's calls, minutes, new customers and decisions waiting. Deciding a request only records it: nothing is booked or sent. Seven deliberate faults were each caught, one only after a test was strengthened. **Still open, needing real calls by the owner:** the 50 measured turns, a transfer answered and unanswered, interrupting the assistant, and Claude switched off with the fault switch on the live site |
| 2.6 | Complete. A caller can always leave a message. If Claude fails or is too slow, the assistant takes one with a fixed script. If the live connection fails, Twilio's speech recognition takes one. If the app is down, Twilio plays a fixed message, from `deploy/twilio/unavailable.xml`, which is attached to the number at 2.7. The fault switches `FAULT_CLAUDE_OFF` and `FAULT_RELAY_OFF` are refused in production. Thirteen deliberate faults were each caught. **To confirm on real calls at 2.7:** how well Twilio's speech recognition hears a message, that the "Primary handler fails" address is used when the app is down, and what Twilio sends when a caller hangs up during the message |
| 2.5 | Complete. Answering rules under Settings > Calls, owner only. Calls can be transferred to the owner's phone, during opening hours, at any time, or (added 25 December 2026) only for an emergency. After hours, the assistant can be limited to taking messages. Sales calls and recorded messages can be ended without an email, and numbers can be blocked. Twilio's `end` message and its action callback follow Twilio's documents, but whether `end` waits for the last words to be spoken, and whether a new `<Connect>` after `<Dial>` works, are **to confirm on real calls at 2.7**. Thirteen deliberate faults were each caught |
| 2.4 | Complete. Messages are taken by the assistant on the call and pulled out by the summary, so no new tool was needed. Approval requests are recorded and listed in the email; deciding them in the dashboard comes at 2.8. Tested with scripted and practice models; three real-Claude summary checks were added to `evals/` and not yet run. Seven of eight deliberate faults were caught; the eighth was harmless, because the database refuses a second summary for a call |
| 2.3 | Complete. Callers become customers by phone number; withheld numbers are recorded without one. Owners set questions for callers (Assistant settings) and how long transcripts are kept (Business details, default 90 days). Answers to the questions stay in the transcript; step 2.4's summary will pull them out, including the caller's name. Six deliberate faults were each caught, two only after the tests were strengthened |
| 2.2 | Complete. `websockets` 17.4 added. Tested only with the pretend Twilio line in `tests/phone.py`: five deliberate faults were each caught. Not yet seen against the real Twilio, in particular which address it signs when opening the connection |

## Steps

Each step ends with passing tests and a working application. Nothing in steps 2.1 to 2.6 touches a real phone or costs money.

| # | Step | Done when |
|---|---|---|
| 2.1 | **Twilio adapter and incoming calls.** Phone-number table with RLS, signed voice webhook, labelled mock, `twilio` package | A forged, replayed or unsigned webhook has no effect; an unknown number gets a polite static message |
| 2.2 | **Live conversation.** ConversationRelay WebSocket, greeting with AI disclosure, streamed replies through the existing tool loop, interruptions, reconnects | In the simulator, an interrupted reply keeps only what was heard; a reconnect resumes the call |
| 2.3 | **Customers and calls.** Minimal customer records, call records, transcript turns with a retention period, intake questions from the business's settings | A call creates or matches one customer by phone number; transcripts expire as configured |
| 2.4 | **Messages, summaries and notifications.** Message-taking, end-of-call summary, owner email, approval requests for anything needing the owner | Every finished call produces a summary and one email, even if the email is retried |
| 2.5 | **Answering rules and transfers.** Business hours, after-hours behaviour, transfer to the owner, spam screening | An unanswered transfer returns to message-taking; after hours follows the owner's rule |
| 2.6 | **Failure paths.** Claude slow or down, WebSocket lost, API down (static fallback) | With Claude or the WebSocket disabled, a caller can still leave a message |
| 2.7 | **Real number and measurement.** Number settings page, voice choice and preview, connect the Railway site to Twilio, real calls | 50 measured turns: median under 1.5 s and p95 under 2.5 s from end of speech to first audio |
| 2.8 | **Dashboard and acceptance.** Calls and customers pages, documents | The acceptance script below passes |

## Acceptance script

1. Ring the business's number. The greeting names the business and says the assistant is an AI.
2. Ask the standard home clean price. It says $120 aloud, and nothing else.
3. Interrupt it mid-sentence. It stops, and does not assume you heard the rest.
4. Ask to speak to the owner. Your phone rings; let it go unanswered and the caller is offered to leave a message.
5. Leave your name and a message, and hang up.
6. Within a minute the owner has an email summary, and the dashboard shows the call and a new customer record.
7. Switch Claude off with the labelled fault switch and call again. The caller can still leave a message.
8. Send a forged webhook and a replayed one. Neither has any effect.

Steps 2.1 to 2.6 are covered by automated tests with the simulator. The real calls in steps 1 to 7 are run by hand at 2.7 and 2.8,
with your approval.

## Compliance notes

Product safeguards, not legal advice; counsel review is listed in Phase 5.

- The AI disclosure is part of every greeting and cannot be removed.
- Calls are transcribed so the assistant can answer. Transcripts are kept for a period the owner sets (default 90 days), then erased.
- No recording, no outbound calls and no texts in this phase.
- Full phone numbers and transcripts never appear in logs.
