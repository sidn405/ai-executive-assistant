# Phase 3 Implementation Plan: Business Management

**Outcome:** the assistant runs the business's day-to-day records. Callers can ask for appointments, and the owner approves them. Customers,
leads and tasks are kept in one place. Quotes and invoices go out with the business's branding. The owner gets a morning briefing and can
give the assistant instructions by phone. Uploaded documents are answered from as well as the knowledge base.

**Status:** approved 15 December 2026. Decisions P4 to P7 are made at their steps, with prices. Nothing that needs a new vendor, a paid service or your accounts starts without your yes.

**Not in Phase 3:** payments and Stripe (Phase 4), automations and outbound calls (Phase 4), texting (needs 10DLC registration).

## Decisions for you

| # | Decision | Proposal | Why, and what it costs |
|---|---|---|---|
| P1 | Order of work | Build the steps that need no outside accounts first (3.1 to 3.5), while you set up Google and Microsoft | Calendar sync and email depend on approvals at Google and Microsoft that take days to weeks |
| P2 | Appointment booking by the assistant | The assistant offers free times from stored hours and service lengths, then records a **pending** appointment that holds the slot. Only the owner's approval confirms it | `commitment` tools always need owner approval. A held slot means two callers can't be promised the same time |
| P3 | Quotes and invoices | Drafted by the assistant or the owner; **sent only after the owner approves each one**. Amounts come from stored prices; anything else is marked as a price exception. **Decided 15 December 2026:** until step 3.8 they go from the app's own sending address under the business's name, with replies to the business's email | `financial` tools always need approval. No payment collection until Stripe in Phase 4 |
| P4 | PDF documents | **Approved 15 December 2026:** WeasyPrint, a Python package that turns HTML into PDF (needs Pango, installed in the image and on the Mac with Homebrew) | Free and open source. Branding comes from the business's logo and colours |
| P5 | Uploaded files | **Decided 15 December 2026: kept in the database,** up to 10 MB a file and 200 MB a business, downloaded only through the app's own membership check | No new vendor or bucket to secure, and backups include them. A Railway volume can't be shared between the web server and the worker. A bucket can come later if businesses need more room |
| P6 | Embeddings for document search | **Decided 15 December 2026: Voyage AI, `voyage-4-lite`,** after words alone found 7 of 10 held-out questions against the agreed 85%. Document text and callers' questions are sent to Voyage; you opt out of their training use | Anthropic has no embeddings service (decision D7). $0.02 per million tokens after 200 million free: pennies a month for one business. With it off, search uses words alone |
| P7 | Email | **Sending** through Resend from the business's own address, once its domain is verified. **Reading** the inbox (Gmail, Outlook) only after Google's verification and security assessment, which needs a quote | Gmail reading uses restricted scopes (see [COSTS.md](COSTS.md) §4). No email leaves without approval or a category rule you set |
| P9 | Calendars | **Decided 15 December 2026: two-way sync with Apple iCloud, Google and Outlook, Apple first** because the owner uses it. All three are free | Apple has no app approval: each owner makes an app-specific password in their Apple account and enters it in the app's settings, where it is stored encrypted and never shown again. Google and Microsoft need free app registrations. A paid service covering all three was not chosen |
| P8 | Owner voice commands | The owner rings the business's number from their own phone and gives a PIN. Caller ID alone is never enough, because it can be faked. Actions by voice are limited to what the dashboard allows, with the same approvals | Lets the owner say "move Dana to Friday" or "what's on tomorrow?" |

## What you do yourself

1. **Approve this plan,** or change any decision above.
2. **Apple:** when step 3.7 comes, make an app-specific password in your Apple account and type it into the app's settings yourself, never into this chat. I'll give the exact steps.
3. **Google:** create a Google Cloud project with an OAuth client for Calendar (step 3.7). Calendar scopes need Google's ordinary verification, not the security assessment. I'll give the exact steps.
4. **Microsoft:** register an app in Microsoft Entra for Outlook calendars (step 3.7).
5. **Voyage AI (P6):** create an account, add a payment method (normal rate limits, and needed to opt out), **opt out of training** under Organization, Terms of Service, then create an API key. Put it in Railway as `VOYAGE_API_KEY`, with `EMBEDDINGS_PROVIDER=voyage`, on the app and worker services, and in your local `.env` for measuring. Never in this chat.
6. **Decide P7** when step 3.8 comes, with the prices in front of you.

## Steps

Each step ends with passing tests, a working site and updated documents. Steps 3.1 to 3.5 need no outside accounts.

| # | Step | Done when |
|---|---|---|
| 3.1 | **Full customer records.** Add and edit customers by hand, email addresses, notes, search, and merging duplicates with every call, note and request moved across | A merge keeps everything from both records, is audited, and can't mix two businesses |
| 3.2 | **Leads.** A lead's stage (new, contacted, quoted, won, lost) and estimated value, kept separate from revenue | The dashboard shows estimated lead value and never adds it to revenue |
| 3.3 | **Tasks and reminders.** From the owner, from calls ("call Dana back"), with due dates and reminder emails | A reminder is sent once, even if the worker restarts |
| 3.4 | **Calendar and appointments.** Working hours, service lengths, buffers and closures give free times. The assistant offers times and holds a pending appointment; the owner approves or declines | Fifty simultaneous attempts on one slot produce exactly one booking |
| 3.5 | **Quotes and invoices.** Line items from stored prices, numbering, tax, branding, PDF preview and download, sending by email after approval | Every document type previews, downloads and carries the business's branding |
| 3.6 | **Document upload and search.** PDFs and text uploaded to the knowledge base, split and searched, answered from with the source named. Vectors from Voyage AI (P6) | Retrieval meets an agreed accuracy on a test set, with no cross-tenant results |
| 3.7 | **Apple, Google and Outlook calendars.** Two-way sync of appointments, with free/busy from the owner's own calendar. Apple first, through its standard calendar protocol (CalDAV); the Python package for it is a new dependency, approved at this step | Appointments sync both ways with a real iCloud, Google and Outlook calendar |
| 3.8 | **Email.** Sending from the business's address, drafts for approval, category rules. Reading the inbox once P7's verification is done | No email leaves without approval or an explicit category rule |
| 3.9 | **Briefings and voice commands.** A morning email with today's appointments, tasks, calls and decisions; the owner's PIN-protected phone line | The briefing has only stored figures; a wrong PIN gets nothing |
| 3.10 | **Dashboard and acceptance.** The remaining Phase 3 pages and figures, and the acceptance script below | The script passes |

## Progress

| Step | State |
|---|---|
| 3.1 | Built. Adding and editing customers, phone numbers and email, an address, notes, search, and merging duplicates. A merge moves contacts, calls, requests and notes, waits for any call arriving from the duplicate's number, and is audited. Notes stay out of the assistant and out of the audit log. Eleven deliberate faults were each caught, one only after a test was added for a call arriving during a merge. A deadlock between a merge and an arriving call, found during step 3.2, was fixed there: merges now take a lock that doesn't block a call saving its record |
| 3.2 | Built. Leads with stages and the owner's own estimate. A call asking for a booking or quote makes one lead, with no value; leads move with a merge. The home page shows open leads, their estimated value (labelled as estimates, not revenue, with how many have none) and leads won in 30 days; revenue stays "not built yet" until invoices. Eleven deliberate faults were each caught, one only after a test was strengthened |
| 3.3 | Built. Tasks with notes, a due time, a customer and one email reminder; a call asking for a callback makes a task with no due time. The reminder is a job in the outbox at the chosen time, sent to whoever made the task (the owners, for one from a call), and sent once: the job locks the task, sends only if it is open, still set for that time and not yet sent, and gives the mail provider a key that makes a repeat do nothing. Tests run it twice and with the sent mark lost. The home page counts tasks to do, overdue and due later today. Twelve deliberate faults were each caught, one only after a test was added for an admin's reminder |
| 3.4 | Built. Free times come from opening hours (including hours past midnight), closures, service lengths, a buffer, one hour's notice and a booking window. On a call the assistant offers them and holds one with `hold_appointment`, a commitment that only records a pending appointment for the owner to approve or decline on the new Calendar page; at most two a call, and none from a dashboard test conversation. The call email lists held times, and a held time replaces the summary's own booking request. The owner adds, moves and cancels appointments, and customers' pages and the home page show them. **Fifty simultaneous attempts on one time give exactly one booking:** the database's exclusion constraint refuses overlaps, and the test runs fifty holds at once on separate connections. Twenty-three deliberate faults were each caught. Also fixed: the call email still said approving in the dashboard "comes later". Not built here: sending confirmations to customers, and calendar sync (step 3.7) |
| 3.5 | Built. Quotes and invoices with lines from stored prices; a price changed or typed by hand is marked and must be confirmed before issuing. Numbers (Q-0001, INV-0001) have no gaps, even when several are issued at once, and an issued document can't change, only be sent and marked accepted, declined, paid or void. Tax, colour, logo, terms and footer come from the business's settings. Every document previews and downloads as a branded PDF (WeasyPrint); the page escapes what was typed and the renderer fetches nothing. Sending is the owner's approval: one email per request, sent once by the outbox with the PDF attached, from the app's address under the business's name, with replies to the business. On a call the assistant may **draft** one quote from stored prices with `draft_quote` (financial), which the owner checks, issues and sends; it tells the caller no price is agreed, and gives a total only from prices marked shareable. A quote becomes an invoice in one step, merges move documents, and the home page shows outstanding invoices and those marked paid, labelled as not revenue. Thirty deliberate faults were each caught, one only after a test was strengthened. Not built here: taking payments (Stripe, Phase 4), sending from the business's own address (step 3.8), and moving a lead to "quoted" by itself |
| 3.6 | Built, with meaning search waiting for your Voyage key. A **Documents** page uploads PDFs, text and Markdown (up to 10 MB; 100 files and 200 MB a business), shows the text it read, switches a document off, renames, deletes and downloads it, and tries a question. PDFs are read in a separate, limited process; files are kept in the database. On calls and in Try it, the assistant's `search_documents` tool answers from passages and names the document and page; passages are data, never instructions, and never a source of prices or times. Search merges words (Postgres full-text) with meaning (Voyage AI, indexed in the background); if Voyage is slow or down, words alone answer. **Measured:** words alone find the right passage in the first three for 20 of 20 tuning questions but only 7 of 10 held-out ones, short of the agreed 85%; the same check with Voyage (`evals/test_retrieval.py`) is still to run, with your key. No business can find another's documents, by words or by meaning. Twenty deliberate faults were each caught, four only after tests were added. Not built here: reading scanned PDFs (they're refused with a note to use text recognition), Word files, and website imports |

## Acceptance script

1. A caller asks for a deep clean on Friday. The assistant offers free times, holds one and says the owner will confirm.
2. The owner approves it in the dashboard. It appears in the owner's Google calendar, and the customer's record shows it.
3. Fifty simultaneous attempts on one slot leave exactly one booking.
4. The owner creates a quote from stored prices. Its PDF carries the business's logo; it is sent only after approval.
5. An uploaded policy document answers a caller's question, naming the source, and no other business can find it.
6. The morning briefing lists the day's appointments, tasks and decisions waiting.
7. The owner rings in, gives the PIN and asks what's on tomorrow. A wrong PIN gets nothing.

## Costs during Phase 3

Prices are confirmed at each decision; none of these start without your approval.

| Item | Estimate |
|---|---|
| Claude for calendar, quotes and briefings | Within the existing daily limits ($1 per business, $5 for the site) |
| Embeddings (P6) | $0.02 per million tokens after 200 million free; a 100-page handbook is about 50,000 tokens |
| File storage (P5) | In the database: no separate charge, within Railway's storage |
| Apple, Google and Microsoft calendar access | Free. Apple needs no registration; Google and Microsoft apps are free to register. Gmail reading needs a security assessment, priced on request |
