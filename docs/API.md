# API Design

Base path `/api/v1`. JSON, `snake_case`, UTC ISO 8601 timestamps. Money is integer minor units plus a currency code.

## Conventions

| Topic | Rule |
|---|---|
| Authentication | `vea_session` cookie (`HttpOnly`, `Secure`, `SameSite=Lax`) |
| Tenant | `X-Tenant-Id` on all tenant routes, checked against membership |
| CSRF | `X-Requested-With: vea` and a matching `Origin` on state-changing requests |
| Errors | RFC 9457 `application/problem+json` with a stable `code` and a `request_id` |
| Other tenants' records | `404`, never `403`, so existence is not revealed |
| Lists | Cursor pagination: `?limit=&cursor=` returns `{items, next_cursor}`. Short capped lists (services and FAQs, 200 each; templates; sessions) return a plain array |
| Retries | `Idempotency-Key` on operations that send, charge or call |
| Concurrent edits | `version` field on the business profile and assistant; stale writes return `409`. Services and FAQs have none: only the fields sent change, and the last write wins |
| Partial updates | `PATCH` changes only the fields sent. Unknown fields are refused, and `""` clears an optional one |
| Types | OpenAPI schema generates the frontend's TypeScript types |

Roles: `owner` > `admin` > `member`. Platform administrators are separate and have no tenant role.

Request bodies are limited to 4 MB, except an uploaded document (14 MB, a 10 MB file as base64). A larger body gets `413 body_too_large` before it is read.

## Phase 1 endpoints

| Method and path | Access | Purpose |
|---|---|---|
| `POST /auth/register` | Public | Create account, send verification email. `terms_version` is the version agreed to; `409 terms_changed` when it isn't the one in force |
| `POST /auth/agree-to-terms` | Signed in | `version`. Records it. `GET /auth/me` says `terms_due` until then |
| `POST /auth/verify-email` | Public | Consume verification token. Needs the password, and signs in |
| `POST /auth/resend-verification` | Public | Uniform response |
| `POST /auth/login` | Public | Start session. Someone with two-step sign-in gets `403 code_needed` once the password is right, and sends all three again with `code`: from the app, or a recovery code. `403 wrong_code` |
| `POST /auth/logout` | User | Revoke current session |
| `POST /auth/forgot-password` | Public | Uniform response |
| `POST /auth/reset-password` | Public | Consume token, revoke all sessions |
| `POST /auth/change-password` | User | `password`, `new_password`, and `code` if two-step sign-in is on. Signs out every other device and ends links sent before |
| `POST /auth/change-email` | User | `password`, `email`, and `code` if on. Emails a link to the new address and a notice to the present one. The answer is the same if another account has the address. `409 operator_email` for the site's operator |
| `POST /auth/confirm-new-email` | Public | `token`, `password`. The address changes only now |
| `GET /auth/two-step` | User | `on`, `recovery_codes_left`, `available` (false when the site has no key to seal with) |
| `POST /auth/two-step/start` | User | `password`. The key for an authenticator app, as text, link and QR code. Nothing changes until `/confirm` |
| `POST /auth/two-step/confirm` | User | `code` from the app, within an hour. Turns it on and returns ten recovery codes, shown once |
| `POST /auth/two-step/recovery-codes`, `/off` | User | `password`, `code`. New codes in place of the old, or turned off |
| `POST /auth/delete-account` | User | `password`, and `code` if on. Erases the person at once. `409 only_owner` while a business that isn't being deleted has no other owner; `409 operator_account` for the site operator's |
| `GET /auth/me` | User | User and memberships, each with the business's `status` and, while it is being deleted, `erase_after` |
| `GET /auth/sessions`, `DELETE /auth/sessions/{id}` | User | Review and revoke sessions |
| `POST /tenants` | Verified user | Create a business, become its owner |
| `POST /tenants/demo` | Signed in | Adds the fictional demonstration business, filled in and marked `is_demo`. Counts towards the same daily limit as `POST /tenants` |
| `GET /team` | Admin | `people` with their role, `invitations` still waiting, whether the plan includes colleagues (`can_invite`) and which `plans` do |
| `POST /team/invitations` | Owner | `email`, `role` (admin, member). Emails a link that works once, for 7 days. The same address again replaces it. 20 a day for each business. `402 plan_no_colleagues`, `409 already_here` |
| `DELETE /team/invitations/{id}` | Owner | Takes it back |
| `PATCH`, `DELETE /team/{user_id}` | Owner | Changes a role, or removes someone, from their next request on. `409 last_owner` |
| `POST /team/leave` | Member | Leaves the business. Works on any plan, and while the business is closed |
| `POST /business/download` | Owner | `password`, and `code` if on. A zip file of everything the business has. 5 an hour. Works while it is closed |
| `POST /business/delete` | Owner | `password`, and `code` if on. Closes it now, erases it after 30 days, and returns `erase_after`. `409 already_deleting` |
| `POST /business/keep` | Owner | Undoes deleting it. `409` `not_deleting`, `too_late` |
| `POST /invitations/look` | Public | `token`. The business's name, the address, the role, and whether the address has an account |
| `POST /invitations/accept` | User | `token`. Only for the invited address: `403 other_account` |
| `POST /invitations/accept-as-new` | Public | `token`, `full_name`, `password`, `terms_version`. Makes the account, joins and signs in: the link proves the address. `409 has_account` |
| `GET`, `PATCH /business-profile` | Member / admin | Business details, policies, hours and closures. `hours` and `closures` replace the whole list. `email_silent_calls` (default false): whether a call where the caller said nothing is emailed; it is always in call history. `briefing_at` (default null, off): when the owners' morning email goes out, in the business's time zone, on the hour or half hour from 04:00 to 12:00 |
| `GET`, `POST /services`; `PATCH`, `DELETE /services/{id}` | Member / admin | Offerings and approved prices. Names are unique within a business. `price_type` per_unit has a rate in `price_minor`, a `unit_name` (sq ft, room) and an optional `minimum_minor`; tiered has a `unit_name` and `price_tiers`, 1 to 10 bands of `up_to` (whole, rising) and `price_minor`, and no `price_minor` |
| `GET`, `POST /faqs`; `PATCH`, `DELETE /faqs/{id}` | Member / admin | Approved answers. One without an answer cannot be active |
| `GET`, `PATCH /assistant` | Member / admin | Name, personality, language, greeting, voice preferences. `opening` is the greeting as customers get it |
| `GET /calls` | Admin | Newest first, 50 at a time; `before` (the last call's `started_at`) for the next page, `customer_id` to filter. Each call has its status, transfer, spam and fallback fields and its summary, or none until written, and `caller_name_differs`: the caller gave another name than the customer's (one only adding to the other, like Jason and Jason Reyes, is the same) and the owner hasn't settled it |
| `POST /calls/{id}/caller-name` | Admin | `choice`: rename (the customer takes the caller's name), new_customer (this call and its quote, appointment, lead, task and requests move to a new customer with the caller's name; the phone number stays) or keep. `409 names_match` when there is nothing to settle. Audited, without the names |
| `GET /calls/{id}` | Admin | Also `transcript`, as caller, assistant and phone-system lines, or none once erased, and the call's approval requests |
| `GET /customers` | Admin | Most recent first, up to 500, without merged ones. `q` matches part of a name, email or phone number (digits match however the number is written) |
| `POST /customers`, `GET`, `PATCH /customers/{id}` | Admin | Name, address, `contacts` (phone and email), calls and last call. A merged customer has `merged_into_id` and can't be changed (`409 already_merged`) |
| `POST /customers/{id}/contacts`, `DELETE /customers/{id}/contacts/{contact_id}` | Admin | `{"kind": "phone" \| "email", "value"}`. `409 contact_taken` when another customer has it: merge them instead. Adding one the customer already has changes nothing |
| `GET`, `POST /customers/{id}/notes`, `DELETE /customers/{id}/notes/{note_id}` | Admin | The owner's notes, newest first. The assistant never sees them; the audit log records that a note changed, not its words |
| `POST /customers/{id}/merge` | Admin | `{"other_id"}`. Moves the other's contacts, calls, requests and notes here, fills a missing name or address, and leaves the other empty, pointing here. Audited with the counts moved. Not reversible |
| `GET /leads` | Admin | Open ones first, up to 500. `stage` = open, new, contacted, quoted, won or lost; `customer_id` to filter |
| `POST /leads`, `GET`, `PATCH /leads/{id}` | Admin | `title`, `stage`, `estimated_value_cents` (strict whole cents, or null). Won or lost sets `closed_at`; another stage clears it. No delete. A call whose summary asks for a booking or quote makes one lead itself, with no value |
| `GET /tasks` | Admin | `status` = open (default), done or all; `customer_id` to filter. Open ones by due time, those with none last; up to 500 |
| `POST /tasks`, `PATCH`, `DELETE /tasks/{id}` | Admin | `title`, `notes`, `due_at`, `remind_at` (with a time zone), `customer_id`; `done` in a change. `422 reminder_in_past` for a reminder more than 5 minutes past. A new reminder time gets its own reminder; null stops it. A call whose summary asks for a callback makes one task itself, with no due time |
| `GET /appointments` | Admin | By start, up to 500. `starts_from`, `starts_before`, `status` (pending, confirmed, declined, cancelled), `customer_id` to filter |
| `POST /appointments` | Admin | `starts_at` (with a time zone), `service_id` and/or `title` and `minutes` (5 to 1440), `customer_id`, `notes`. Confirmed at once, at any time the owner chooses. `409 time_taken` if it overlaps another pending or confirmed appointment and its buffer; `422 length_needed`, `title_needed` |
| `PATCH /appointments/{id}` | Admin | `title`, `notes`, `starts_at` (keeps the length and buffer). `409 time_taken`; `409 not_active` once declined or cancelled |
| `POST /appointments/{id}/decision` | Admin | `{"decision": "approved" \| "declined"}` for one the assistant held. Declining frees the time. Contacts nobody. `409 already_decided` |
| `POST /appointments/{id}/cancel` | Admin | Frees the time. `409 not_active` |
| `GET /appointments/free-times` | Admin | `service_id`, `from_date`: the start times the assistant would offer over seven days |
| `GET`, `PUT /appointments/settings` | Admin | `buffer_minutes` (0 to 240), `booking_days_ahead` (1 to 365). Audited |
| `GET /documents` | Admin | Quotes and invoices, newest first, up to 500, without lines. `kind` (quote, invoice), `status`, `customer_id` to filter |
| `POST /documents` | Admin | A draft: `kind`, `customer_id`, `lines` (1 to 50: `service_id` and/or `description`, `quantity`, `unit_price_cents`), `notes`, `tax_rate_bp` (825 is 8.25%). A line's price is the service's stored price unless given; a price not taken unchanged from a service is marked `price_exception`. `422 price_needed`, `description_needed`, `currency_mismatch` |
| `GET /emails` | Admin | Emails to customers. `status` = waiting (drafts, oldest first; the default), sent (queued and sent, newest first) or all; `customer_id` to filter; up to 200. Each says who wrote it (`category`: owner, assistant, or an appointment rule's), `held_reason` when a rule's email waits instead, `address_from_caller`, and `sent_by_rule` |
| `POST /emails` | Admin | `subject`, `body`, `to_email` and/or `customer_id` (the customer's first email address when `to_email` is left out), `send` (send now, else a draft). `422 email_needed`. Sent from the app's address under the business's name, with replies to the business's email |
| `PATCH /emails/{id}` | Admin | Drafts only: `to_email`, `subject`, `body`. `409 not_a_draft` |
| `POST /emails/{id}/send`, `/discard` | Admin | Sending is the approval: queued, then sent once by the outbox. `409 not_a_draft`; `429 too_many_emails` after 100 approved in an hour |
| `GET /emails/rules`, `PUT /emails/rules` | Admin to read, owner to change | `appointment_confirmed`, `appointment_changed` (moved, cancelled or declined), `appointment_reminder` (the day before): each `off` (the default), `draft` or `send`. Only emails written from stored appointments have rules. Changes by people in the app or on the owner's phone line count; changes from a synced calendar don't. Over 20 automatic emails in an hour, the rest wait as drafts |
| `GET /documents/{id}` | Admin | With its `lines` and `sends` (emails of it), its `call_id`, and `caller_said` when the call's caller gave another name than the customer's, until settled |
| `PATCH /documents/{id}` | Admin | Drafts only: `customer_id`, `lines` (replaces them all), `notes`, `tax_rate_bp`. `409 not_draft` |
| `DELETE /documents/{id}` | Admin | Drafts only. Issued documents are kept. `409 not_draft` |
| `POST /documents/{id}/issue` | Admin | Gives the next number (Q-0001, INV-0001, without gaps), today's date, and a valid-until or due date. It can't change after this. `{"confirm_exceptions": true}` is required when any line is a price exception (`422 exceptions_unconfirmed`). Sends nothing |
| `POST /documents/{id}/close` | Admin | `outcome`: accepted or declined for quotes, paid or void for invoices. Paid only records it: no payment is taken. A payment page the customer has open is closed first, so `503 payments_unavailable` if the provider can't be reached. `409 not_issued`, also when they have just paid by card; `422 wrong_outcome` |
| `POST /documents/{id}/invoice` | Admin | A draft invoice with an issued or accepted quote's lines |
| `POST /documents/{id}/send` | Admin | `202`. The owner's approval to email it: `to` (the customer's first email if left out) and `message`. Sent once by the outbox, from the app's address under the business's name, with the PDF attached and replies to the business's email. `409 not_sendable` for drafts, void invoices and declined quotes; `422 email_needed`; `429 too_many_sends` after 5 in an hour |
| `GET /documents/{id}/pdf` | Admin | The branded PDF. The business is named by `?business=` because it is opened by a plain link; the membership check is the same. `download=true` to save it |
| `GET`, `PATCH /documents/settings` | Admin | Colour, tax name and rate, days a quote stays valid, days to pay, footer, and the next numbers. Audited |
| `PUT`, `DELETE /documents/settings/logo` | Admin | `data`: a PNG or JPEG of up to 2 MB, base64. Decoded and saved again as a PNG of at most 400 pixels a side. `422 unusable_image`. `GET` returns it, with `?business=` |
| `GET /knowledge/documents` | Admin | Uploaded documents, newest first, without their contents |
| `POST /knowledge/documents` | Admin | `filename` and `data` (base64, a file of up to 10 MB), optional `title` (else a Markdown file's first heading, else the file name). PDF, `.txt` or `.md`. Read and split into passages before anything is stored; a PDF is read in a separate process with time, memory, page (500) and text limits. `422 unsupported_file`, `empty_file`, `unreadable_file` (also encrypted, too many pages, too much text), `no_text` (a scanned PDF); `409 already_uploaded` (same file), `too_many_documents` (100), `storage_full` (200 MB a business); `413 file_too_large`. When embeddings are on, a job indexes it in the background; search works by words meanwhile. Audited with sizes only |
| `PATCH /knowledge/documents/{id}` | Admin | `title`, `active` (off: the assistant and search leave it out). Audited, without the title's words |
| `DELETE /knowledge/documents/{id}` | Admin | The document and its passages. Audited |
| `GET /knowledge/documents/{id}/passages` | Admin | The text as read and split, in order, with page numbers for PDFs |
| `GET /knowledge/documents/{id}/file` | Admin | The file as uploaded, with `?business=` like a PDF quote. A PDF opens in the browser's viewer (`download=true` to save it); text is always a download, served as plain text. `Content-Security-Policy: sandbox`, so nothing in a file runs as this site |
| `GET /calendar/connections` | Owner | The connected calendar accounts, oldest first, up to `max_connections` (5): `id`, `provider` (apple, google, microsoft, mock), `account_name`, the calendar appointments go to (set on at most one account), the calendars that block times, `last_synced_at` and `problem` (signed_out, calendar_gone, unavailable, unexpected). `available` says which providers this site can connect. Never returns a password or token |
| `POST /calendar/connections/apple` | Owner | `apple_id`, `app_password` (an app-specific password). Checked with Apple by listing the calendars, then sealed. If exactly one calendar takes events it blocks times, and takes appointments unless another account already does. `422 calendar_password_refused`; `409 calendar_already_connected` (the same account, in any letter case), `too_many_calendars`, `calendar_not_set_up`; `503 calendar_unavailable`. Ten tries an hour a business. Audited without the account |
| `POST /calendar/connections/practice` | Owner | The labelled practice calendar, whose events are kept with the connection; only where `CALENDAR_MOCK` is on, never in production. One a business |
| `POST /calendar/sign-in/{google\|microsoft}` | Owner | Returns the provider's sign-in `url` (OAuth with PKCE) and sets a short-lived cookie tying the sign-in to this browser. The provider sends the browser back to `GET /calendar/sign-in/{provider}/callback`, which checks the signed state, the cookie and the owner's membership, then adds the account and redirects to `/calendar?connected=…` or `/calendar?calendar_error=…` (`sign_in_expired`, `sign_in_cancelled`, `calendar_already_connected`, `too_many_calendars`, …) |
| `GET /calendar/connections/{id}/calendars` | Owner | That account's calendars, asked of the provider now: `id`, `name`, `writable`. `404 no_calendar` for another business's id |
| `PUT /calendar/connections/{id}/calendars` | Owner | `write_calendar_id` (listed and writable; appointments go there and to no other account, whose own sync then removes the events it wrote; `null`: not to this account), `busy_calendar_ids` (listed ones, up to 20; the write calendar always counts). `404 no_calendar`; `422 calendar_not_writable`, `unknown_calendar`. Queues a sync |
| `POST /calendar/sync` | Owner | Queues a sync of every account now (`202`). `404 no_calendar`; `409 no_calendar_chosen` (no account takes appointments or blocks times), `calendar_signed_out` (all of those are signed out) |
| `DELETE /calendar/connections/{id}` | Owner | Forgets one account, its busy times and links. Events already written stay in its calendar; a Google sign-in is also revoked at Google. If it took appointments, none go anywhere until another calendar is chosen. Audited |
| `GET /knowledge/search` | Admin | `q`: what the assistant would read for that question, best first, at most 4. The same search as the assistant's `search_documents` tool |
| `GET /approvals` | Admin | `status` = pending, approved or declined. Newest first, up to 200 |
| `POST /approvals/{id}/decision` | Admin | `{"decision": "approved" \| "declined"}`. Records the decision once (`409 already_decided` after), audited. It books, sends and promises nothing |
| `GET /phone-numbers` | Admin | The business's active numbers |
| `GET /phone-numbers/offer` | Owner | Whether a number can be picked now, and if not why (`standing`); whether the last one picked couldn't be bought; whether numbers are pretend |
| `GET /phone-numbers/available?area_code=312` | Owner | Up to eight US local numbers for sale. With the next, at most 40 an hour for each business |
| `POST /phone-numbers` | Owner | `{e164}`. `202`: a job buys it. Read the offer until it is no longer `buying`. `409 number_taken`, or `number_` and the standing |
| `GET /setup` | Owner | The 16 steps of setting up in order, each `done`, `to_do`, `later` or `not_included`, and how many are done |
| `PUT /setup/{step}` | Owner | `{choice}`. `done` only for steps that start with a usable choice and for `finish`; `later` only for those that can wait. Any other step is done by saving its details |
| `GET /subscription` | Admin | The business's plan (or none), what it has used this period, every plan, whether it pays, and its `standing` (`ok`, `past_due`, `unpaid`, `ended`, `plan_needed`; the last three have no chats or live answering). Every `/subscription` address below that uses the payment service gets `409 payments_off` while payments are off. At most 30 requests in 10 minutes a person. The site's operator can give a plan to a business that doesn't pay on the admin page or with `python -m app.operator set-plan`, audited as `platform_admin` with a reason |
| `POST /subscription/checkout` | Owner | `{"plan"}`. The address of the payment page; nothing changes until it is paid. `409 already_subscribed` |
| `POST /subscription/refresh` | Owner | Asks the payment provider again, after coming back from its page. Returns the subscription |
| `POST /subscription/upgrade-cost` | Owner | `{"plan"}`. `due_now_cents`, the provider's own sum; 0 for a smaller plan |
| `POST /subscription/change` | Owner | `{"plan"}`. Bigger: now, paid now, or `402 card_declined` and nothing changes. Smaller: next period. The current plan: undoes a waiting smaller one. `409` `payment_due`, `cancelled` or `change_waiting` |
| `POST /subscription/cancel`, `/resume` | Owner | Ends the plan with the period, or keeps it |
| `PUT /subscription/extra-minutes-cap` | Owner | `{"minutes"}`, null for no limit |
| `POST /subscription/portal` | Owner | The address of the provider's page for the card and invoices |
| `GET /online-payments` | Admin | Whether customers can pay invoices by card: `mode` (`off`, `mock`, `test`, `live`; only the last is real money), `state` of the business's own account, the owner's switch, the site's share |
| `POST /online-payments/connect` | Owner | The address of the provider's page for opening or finishing the account. `409 payments_off`, `demo_business` (a demo never takes real money) |
| `POST /online-payments/refresh` | Admin | Asks the provider how the account stands |
| `PUT /online-payments/enabled` | Owner | `{"enabled"}`. `409 not_connected` |
| `GET /documents/{id}/payments` | Admin | An invoice's payment link (null while it can't be paid online) and the card payments received |
| `POST /pay/view` | Anyone with the link | `{"token", "check"}`. The business's name, and the invoice's number, amount, due date and state. The token is in the body so that no log of addresses holds it. `404 no_such_link` |
| `POST /pay/start` | Anyone with the link | `{"token"}`. The address of the provider's page, or null when there is nothing to pay. An open page is reused, so there are never two |
| `GET /automations` | Admin | The business's automations, whether its plan runs them (`included`), which plans do, and what a text may hold in braces for each trigger (`mentions`), and ideas for its industry (`suggestions`) |
| `POST /automations`, `PUT /automations/{id}` | Owner | `name`, `enabled`, `trigger`, `wait_hours`, `schedule` and `customer_id` (only for the `schedule` trigger), and `do`: one of `add_task`, `email_customer`, `prepare_document`. `402 plan_no_automations`; `409 too_many` past 20; `422` `unknown_mention`, `price_needed`, `lines_needed`, `customer_needed`, `trigger_fixed` (a `PUT` can't change the trigger). One can be turned off on any plan |
| `DELETE /automations/{id}` | Owner | With its history and anything still waiting. What it made stays |
| `GET /automations/runs` | Admin | `?automation_id=`. The latest 100 runs: what each did, made, or why it did nothing |
| `GET /supplies` | Admin | Suppliers and supplies, whether the plan has them (`included`), which plans do, and whether orders can be emailed (`can_email`: the business has an address to be answered at) |
| `POST /supplies/suppliers`, `PUT`, `DELETE /supplies/suppliers/{id}` | Admin | `name`, `order_by` (`email`, `phone`, `online`) with the matching `email`, `phone` or `website`, `account_number`, `notes`. `402 plan_no_supplies` (never for a delete); `409 too_many` past 50; `409 order_waiting` when deleting one with an order waiting |
| `POST /supplies/items`, `PUT`, `DELETE /supplies/items/{id}` | Admin | `supplier_id`, `name`, `quantity`, `unit`, `link`, and all or none of `every` (`week`, `month`), `every_count` and `next_on`. `422 day_passed` unless `next_on` is after today; `409 too_many` past 200 |
| `GET /supplies/orders` | Admin | Those waiting, then the latest 100 others. One that waits has `seen`, a fingerprint of all of it, and the exact email if it goes by email |
| `POST /supplies/orders`, `PUT /supplies/orders/{id}` | Admin | `lines` and `note`; `supplier_id` for a new one. A draft: nothing is sent. `409 already_decided` |
| `POST /supplies/orders/{id}/approve` | Owner | `{"seen"}`. By email it is sent; by phone or online it records that the owner placed it. `409` `order_changed`, `already_decided`, `email_needed`; `429 too_many_orders` past 20 emailed in a day |
| `POST /supplies/orders/{id}/discard` | Admin | It is never sent. Works on any plan |
| `GET /outbound-calls` | Admin | Whether the site and the plan have calls to customers, whether it is a practice line, the number they come from, the calling hours, and the calls: those to come, then the latest 100. One that waits has its `opening` words, any `problem`, and `seen` |
| `PUT /outbound-calls/rules` | Owner | Calling hours by the customer's clock (8 AM to 8 PM at the widest), weekends, and the most calls a day |
| `GET /outbound-calls/people` | Admin | Customers' numbers and what each agreed to. `q` is part of a name or number |
| `POST /outbound-calls/people/agreed` | Admin | Records an agreement: `number`, `how`, `timezone`, `confirmed`. After "no more calls": `409 asked_to_stop` unless `again`, owners only |
| `POST /outbound-calls/people/remove` | Admin | Takes a number off and cancels calls waiting for it |
| `GET /outbound-calls/subjects` | Admin | A customer's coming appointments and unpaid invoices |
| `POST /outbound-calls` | Admin | Prepares a call; nobody is called. `422` `objective_selling`, `objective_harmful`, `objective_unclear`; `402 call_plan`; `409 call_…` for any other check that fails |
| `POST /outbound-calls/{id}/approve` | Owner | With `seen`; `409 call_changed` if it isn't what was seen. Dialled now or when calling hours next open |
| `POST /outbound-calls/{id}/cancel` | Admin | Until it is dialled |
| `GET /integrations` | Admin | QuickBooks: `mode` (`off`, `mock`, `sandbox`, `live`), whether the plan has it, the company, `problem`, how many invoices wait, and those that failed and why. Zapier: `app_url`, the key's last four characters, when it was last used and what its Zaps are told of. Also counts of calendars and phone numbers |
| `POST /integrations/quickbooks/sign-in` | Owner | `{"url"}`, where the browser goes; Intuit sends it back to `/integrations/quickbooks/callback`. `402 plan_no_quickbooks`; `409` `quickbooks_not_set_up`, `quickbooks_connected` |
| `POST /integrations/quickbooks/send` | Admin | Tries again every invoice that isn't there. `409 not_connected` |
| `DELETE /integrations/quickbooks`, `/zapier` | Owner | Works on any plan |
| `POST /integrations/zapier/key` | Owner | `{"key"}`, this once. Ends any earlier key. `402 plan_no_zapier`; `409 zapier_not_set_up` |
| `GET /newsletters` | Admin | The latest 100, whether the plan has them (`included`), the month's limit and use, how many people would get one (`audience`), why they are `paused` if they are, and whether the postal address is complete |
| `POST /newsletters`, `GET`, `PUT`, `DELETE /newsletters/{id}` | Admin | `kind`, `subject`, `heading`, `body`, `button_label`, `button_url`. `402 plan_no_newsletters`; `409 not_a_draft` once sent; `409 too_many` past 50 drafts |
| `PUT`, `DELETE /newsletters/{id}/picture` | Admin | `{"data", "shows"}`: a PNG or JPEG in base64, and what it shows. `422 unusable_image` |
| `POST /newsletters/suggest` | Admin | `{"kind", "about"}`. A draft by the assistant, not saved, with what to check |
| `GET /newsletters/{id}/preview`, `/pdf` | Admin | The email as HTML; a flyer as one page to print |
| `POST /newsletters/{id}/test` | Admin | A copy to the person asking. Doesn't count |
| `POST /newsletters/{id}/send` | Owner | `{"people"}`, the number it goes to. `409` `list_changed`, `newsletters_paused`, `newsletter_limit`, `address_needed`, `nobody` |
| `GET /newsletters/people` | Admin | `?customer_id=`, `?q=`. Customers' addresses and what each agreed to, the first 1,000 |
| `POST /newsletters/people/agreed`, `/remove` | Admin | `{"emails", "how", "confirmed": true}`, up to 200; `{"email"}`. `409 unsubscribed` if one of them unsubscribed or marked one as spam, `409 undeliverable` if emails to one came back, and then none are added; `422 not_a_customer` |
| `POST /unsubscribe/view`, `POST /unsubscribe` | Anyone with the link | `{"token"}`; `{"token", "subscribed"}`. `404 no_such_link` |
| `POST /unsubscribe/one-click?t=` | Mail programs | Unsubscribes at once (RFC 8058). `GET` only opens the page |
| `GET /newsletter-files/{token}/picture`, `/logo` | Anyone with the link | The pictures in an email |
| `GET /platform-admin/lock`, `POST /platform-admin/unlock`, `/lock` | Operator | Whether the admin page is open, and until when. Unlocking takes `password` and `code`, for 30 minutes and this session only. `403 wrong_password_or_code`; `429` after 5 tries in 15 minutes. Anyone who isn't the operator gets `404` from every `/platform-admin` address |
| `GET /platform-admin/businesses` | Operator, unlocked | Every business with its plan, usage this period and Claude's cost this month, the plans, and the site's spending today. Logged. `403 admin_locked` while locked, as for all below |
| `POST /platform-admin/businesses/{id}/view` | Operator, unlocked | `{"reason"}` (5 to 200 characters). Owners, last four digits of numbers, usage, costs by month and the operator's changes. Logged with the reason. Never customers, calls, messages or emails |
| `PUT /platform-admin/businesses/{id}/plan` | Operator, unlocked | `{"plan", "reason"}`; null takes the plan away. Logged, and audited in the business's own log |
| `POST /platform-admin/businesses/{id}/suspend`, `/reinstate` | Operator, unlocked | `{"reason"}`. Closes the business, or opens it again; owners are emailed, without the reason. `409 already_so`. Logged, and audited in the business's own log |
| `POST /platform-admin/businesses/{id}/resume-newsletters` | Operator, unlocked | `{"reason"}`. Ends a pause; `409 not_paused` if there is none. Logged, and audited in the business's own log |
| `PUT /platform-admin/plans/{key}` | Operator, unlocked | `price_cents`, `call_minutes`, `chats`, `extra_minute_cents` (null exactly when there are no call minutes), `daily_ai_limit_micros`, `newsletter_emails`, the extras `more_businesses`, `automations`, `supplies`, `quickbooks`, `zapier` and `outbound_calls`, and `reason`; all needed. At once, for businesses already on it too. Logged with the old and new values |
| `GET /platform-admin/log` | Operator, unlocked | The access log, newest first, up to 200 |
| `GET`, `PATCH /answering-rules` | Owner | Transfers to the owner's phone, after-hours behaviour, spam screening and blocked numbers. `version` is 0 until the first save. Phone numbers are normalised to E.164; `transfer_when` other than `never` needs `transfer_number` (`422 transfer_number_needed`). `own_number` is the business's existing number and `forwarding` how its carrier sends calls to the assistant's number (`none`, `all`, `unanswered`; anything but none needs the number, `422 own_number_needed`). Forwarding every call while transfers ring that same number is refused (`422 transfer_loops`), as is ringing the assistant's own number (`422 transfer_to_assistant`), and a transfer is never placed to either at call time. `transfer_when: emergency` puts a caller through at any hour, but only for an emergency. Owner only, to read as well: the number is the owner's own phone |
| `GET`, `PUT`, `DELETE /owner-line` | Owner | The signed-in owner's own phone line: each sees and sets only their own. `PUT` takes `phone` and `pin` (6 to 8 digits) together, and unlocks the line; `422 weak_pin` if the PIN is easy to guess, `409 phone_in_use` if another owner uses that phone. The PIN is never returned. `locked` after five wrong PINs in a row |
| `GET`, `PUT /assistant/permissions` | Owner | Allow, ask or deny per tool. `modes` lists the choices its risk class leaves open. `PUT` replaces all; a tool left out returns to its default |
| `GET /tenants/may-add` | User | Whether this person may add another business, and the names of the plans that allow it. `POST /tenants` refuses with `402 plan_one_business` otherwise |
| `GET /site` | Public | The plans as stored and whether real cards work (`payments`: `off`, `mock`, `test`, `live`), for the home page. Also `contact` (who runs the site) and `terms_version`. Nothing about any business |
| `GET /site/pages/{page}` | Public | `terms`, `privacy` or `refunds`: title, version, text, and whether it is a `draft` |
| `GET /industry-templates` | User | Each industry's suggested services and questions (switched off), and what is in use from the start: questions for callers, speaking style, emergencies, appointment settings |
| `GET`, `POST /conversations` | Member | Your own text conversations: the latest 50 that have a reply. Colleagues do not see each other's |
| `GET /conversations/{id}/messages` | Member | What was said, and the names of any lookups. Thinking and raw lookup results are not sent |
| `POST /conversations/{id}/messages` | Member | Send; reply streams as server-sent events. One reply at a time (`409 reply_in_progress`) |
| `GET /dashboard/summary` | Member | The morning briefing as it stands now (`briefing`, `null` for members), opening status, what the assistant can answer from, the reader's own conversations, and today's cost (`null` for members). `invoices` keeps revenue (`received_last_30_days`: paid by card, less refunds and disputes; `null` while cards can't be taken) apart from invoices marked paid by hand |
| `GET /audit-log` | Owner | Tenant audit trail |
| `GET /dev/outbox` | Local only | Emails the mock mailer held back. Does not exist in deployed environments |
| `GET /health/live`, `GET /health/ready` | Public | Process and dependency health. `ready` also lists `mocked_providers` and `faults`, the fault switches that are on (`claude_off`, `relay_off`); the dashboard shows both |
| `GET /health/working` | Public | For the outside check. 503 when `ready` fails or a background job is over 15 minutes late |

Streaming events: `message.start`, `text.delta`, `text.withdrawn` (drop the text so far: it was a remark before a lookup, not the answer), `tool.started`, `tool.finished`, `message.end`, `error`. `approval.requested` arrives with the first tool that needs approval.

A failure after the stream has started arrives as `error` with a `code` and a `detail` to show: `assistant_timeout`, `assistant_busy`,
`assistant_unavailable`, `assistant_setup`, `assistant_declined`, `spending_limit` or `platform_limit`. The text streamed before it must be
discarded: nothing from a failed turn is stored. If the browser goes away, the reply is still finished and stored.

## Phase 2 endpoints

Provider webhooks sit outside the browser routes: no cookie, no `Origin` check. Each is trusted only after its signature checks out.

| Endpoint | Caller | Notes |
|---|---|---|
| `POST /webhooks/twilio/voice` | Twilio, signed | A call to one of our numbers. Replies with TwiML. The signature is checked against `PUBLIC_APP_URL` (or one of `OTHER_APP_URLS`) plus the path, so that setting must be the address Twilio was given. A forged or wrongly signed request gets `403` and changes nothing; a repeat of the same `CallSid` gets the same reply and is recorded once. Replies with `<Connect><ConversationRelay>`: Twilio speaks the greeting, with its AI disclosure, then opens the live conversation below. Unknown, released and suspended numbers hear that the number is not in service |
| `POST /webhooks/twilio/owner-pin` | Twilio, signed | The digits typed on an owner's registered phone, after `/voice` asked for them with `<Gather input="dtmf">`. The right PIN opens the live conversation as the owner; a wrong one asks again, up to three tries a call; nothing typed is an ordinary call. `attempt` is in the signed address, and a repeat of the same attempt is not counted twice |
| `POST /webhooks/twilio/connect-action` | Twilio, signed | The live conversation ended. When `SessionStatus=failed`, Twilio's own speech recognition takes a message: `<Gather input="speech">` asks for it in the business's language and sends it to `/message`. Nothing is recorded. The call's summary waits two minutes so the message is in it. A `HandoffData` of `{"kind": "end"}` hangs up. When our server ended it with `HandoffData` `{"kind": "transfer"}`, and the call was marked as asking for a transfer, and the answering rules still allow one now, the reply is `<Dial>` to the owner's phone for 20 seconds; otherwise the assistant takes the call back. Blocked numbers hear a short refusal at `/voice` and are not recorded |
| `POST /webhooks/twilio/dial-action` | Twilio, signed | The owner's phone was rung. `DialCallStatus=completed` (they talked) or a caller who hung up (`CallStatus=completed`) ends the call. Otherwise a new `<Connect><ConversationRelay>` says nobody could come to the phone, and the assistant carries on in the same conversation to take a message |
| `POST /webhooks/twilio/message` | Twilio, signed | What the caller said after the live connection failed (`SpeechResult`). Stored once per call, however often Twilio repeats it, then the caller is thanked and the call ends. Nothing said: the caller is asked to call back |
| `WSS /webhooks/twilio/relay` | Twilio, signed | The live conversation. The opening request's `X-Twilio-Signature` is checked before the connection is accepted: Twilio's documents do not say which form of the address it signs, so both the `wss://` and `https://` forms are accepted. **To confirm at step 2.7.** Then `setup` must name our account and a business's number, or the connection closes with 1008 |
| `POST /webhooks/stripe` | Stripe, signed | A subscription was made, changed or ended. The signature is checked before anything is read; a wrong or old one gets `403`. The notice only says which business to ask Stripe about, once per notice, so its contents are never copied. At most 256 KB |
| `POST /webhooks/stripe/connect` | Stripe, signed | Something changed in a business's own account. Its own signing secret. As above, the notice only says what to ask Stripe about |
| `POST /webhooks/resend` | Resend, signed | A newsletter bounced (`email.bounced`), was refused because of an earlier one (`email.suppressed`) or was marked as spam (`email.complained`). The signature is checked first; a wrong one, or one over five minutes old, gets `403`. The email is found by the labels we gave it; other emails' notices are ignored. A repeat changes nothing. `404` without `RESEND_WEBHOOK_SECRET`. At most 256 KB |

## For Zapier

`Authorization: Bearer <key>`, no cookie and no `Origin` check. The key decides the business. `401 key_refused`, `402 plan_no_zapier`, `429`
past 200 requests in 10 minutes for one business.

| Endpoint | Notes |
|---|---|
| `GET /zapier/me` | The business's name, to check a key |
| `POST /zapier/hooks`, `DELETE /zapier/hooks/{id}` | `{"event", "target_url"}` when a Zap is turned on. `422 not_zapier` for any other address; `409 too_many` past 50 |
| `GET /zapier/samples/{event}` | The latest three, with the same fields a Zap is told |
| `POST /zapier/customers` | `name`, `phone`, `email`, `address`. Whoever has the number or address already is returned unchanged, with `new` false |
| `POST /zapier/leads` | As above, with `title` |
| `POST /zapier/tasks` | `title`, `notes`, `due_at` |

## Later phases

| Phase | Resources |
|---|---|
| 2 | `/webhooks/twilio/status`, `/notifications` |
| 3 | Reading an inbox (P7) |
