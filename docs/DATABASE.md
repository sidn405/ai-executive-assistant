# Database Schema and Tenant Isolation

PostgreSQL 18 (no `pgvector`: see `knowledge_chunks`). SQLAlchemy 2 (async) models, Alembic migrations.

## 1. Isolation strategy

One database and one schema. Every business-owned table has a `tenant_id`, and PostgreSQL enforces separation.

**Roles**

| Role | Used by | Rights |
|---|---|---|
| `vea_owner` | Migrations only | Owns tables |
| `vea_backup` | The backup service only, once set up ([BACKUPS.md](BACKUPS.md)) | Reads every table past RLS, and changes nothing |
| `vea_app` | API and worker | Read and write rows; not an owner, no `BYPASSRLS`, no DDL |

**Policy on every tenant table**

```sql
ALTER TABLE services ENABLE ROW LEVEL SECURITY;
ALTER TABLE services FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON services
  USING      (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
  WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
```

With no tenant set the comparison is `NULL`, so the query returns no rows. The default is closed.

**Setting the context**

```sql
SELECT set_config('app.tenant_id', :tenant_id, true);  -- true = this transaction only
```

`app/database.py` is the only module that opens sessions, through `tenant_session`, `user_session` and `system_session` (no business, no user: sign-in and the worker). It must be transaction-scoped. A session-level setting would survive in the connection pool and reach the next request.

**Relationships cannot cross tenants.** Foreign key checks bypass RLS, so a tenant table that has children gets `UNIQUE (tenant_id, id)`
and the children reference both columns:

```sql
FOREIGN KEY (tenant_id, customer_id) REFERENCES customers (tenant_id, id)
```

**Outside RLS.** These lookups happen before a tenant is known:

| Need | Approach |
|---|---|
| Login, sessions, email tokens | Global tables holding no business data, reached only through the auth service |
| List my businesses | Read-only policies on `memberships` and `tenants` show a user their own, and only while no tenant is set |
| Dialled number to tenant | `tenant_for_number`, a `SECURITY DEFINER` function returning only a tenant ID, and only after the provider's signature is checked. `services/calls.py` then opens that business's data |
| Worker claiming jobs | `SECURITY DEFINER` functions `claim_outbox_events` and `finish_outbox_event`; the job then runs in tenant context. Of one business's `calendar_sync` jobs only one is given out at a time, and likewise `quickbooks_invoice`. Finishing a job empties its `payload`, so a function that queues the same row again must put the payload back (`0046` fixed one that didn't). A test lists every such function |
| Forgetting finished work | `forget_finished_work`, run hourly by the worker for all businesses: finished jobs and `webhook_events` over 90 days old, at most 10,000 of each. It returns only a count. Failed jobs stay. The 90 days outlast every repeat those rows guard against |
| Erasing expired call transcripts | `erase_expired_call_transcripts`, run hourly by the worker for all businesses. It deletes only the messages of calls past `transcript_expires_at`, clears the conversation's title and marks the call. `transcript_retention` policies let the owner role reach `calls`, `conversations` and `messages` for it |

**Other stores.** Redis keys start with `t:{tenant_id}:`. File keys start with `{tenant_id}/`. Vector searches run inside RLS.

**Adding a tenant table**

1. Add the model using `TenantOwned`.
2. `uv run alembic revision --autogenerate --rev-id 000N -m "..."`, then call `protect_tenant_table("name")` in that migration. Autogenerate does not see policies.
3. Add one example row to `ROWS` in `tests/test_tenant_isolation.py`. The tests fail until steps 2 and 3 are done.

Migrations run as `vea_owner`, which is also bound by RLS. A migration that changes tenant data must set the tenant context.

**Required tests**

1. Every table with a `tenant_id` column has RLS enabled, forced, and a policy. The test reads the catalog, so a new table without a policy fails CI.
2. For each tenant table, tenant A cannot select, insert, update or delete tenant B's rows.
3. Queries without context return nothing.
4. Context does not leak between requests sharing one pooled connection.
5. A child row cannot reference another tenant's parent.
6. `vea_app` is not a superuser, an owner, or `BYPASSRLS`.

## 2. Conventions

- Primary key `id uuid DEFAULT uuidv7()`: time-ordered and not guessable by counting.
- `created_at`, `updated_at` as `timestamptz`; local time zone stored on the business.
- Money as `bigint` minor units plus `char(3)` currency. Never floating point.
- Phone numbers in E.164. Emails in `citext`.
- Status values are `text` with a `CHECK`, which migrates more easily than enums.
- Indexes on tenant tables lead with `tenant_id`.

## 3. Phase 1 tables

Migration `0001` creates `users`, `tenants`, `memberships`, the business tables, the assistant tables and `audit_log`.
`0002` adds `user_sessions`, `email_tokens` and `outbox_events`. `0004` gives every business exactly one assistant.
`0003` adds `industry_templates` with its two
rows. `0005` adds conversations, messages, usage and the daily spending totals. `0006` (Phase 2) adds `phone_numbers`, `webhook_events` and `tenant_for_number`. `0007` adds `customers`, `customer_contacts`, `calls`, the two call settings and `erase_expired_call_transcripts`. `0008` adds `call_summaries`, `approval_requests` and `calls.owner_notified_at`. `0009` adds `answering_rules` and the call's transfer and spam fields. `0010` adds `calls.fallback`. `0011` (Phase 3) adds `customer_notes` and the customer's `address` and `merged_into_id`. `0012` adds `leads`. `0013` adds `tasks`. `0014` adds `appointments`, the `btree_gist` extension for its exclusion constraint, the profile's `buffer_minutes` and `booking_days_ahead`, and a `(tenant_id, id)` unique key on `services`. `0015` adds `document_settings`, `billing_documents`, `document_lines` and `document_sends`. `0016` adds `knowledge_documents`, `knowledge_chunks`, `sign_bits` and `queue_missing_embeddings`. `0017` adds `calendar_connections`, `calendar_busy_times`, `calendar_event_links`, `request_calendar_sync`, `queue_calendar_syncs` and a `(tenant_id, id)` unique key on `appointments`. `0018` adds the per_unit and tiered price types (`services.unit_name`, `minimum_minor`, `price_tiers`) and `calls.caller_name_kept_at`; going down turns sized services into quote only. `0019` adds `business_profiles.email_silent_calls`. `0021` adds `answering_rules.own_number` and `forwarding`. `0022` adds `business_profiles.briefing_at` and `queue_briefings`, with a read-only policy on `business_profiles` for that function's owner. `0020` lets a business connect several calendar accounts: at most one takes appointments (a unique index on `tenant_id` where `write_calendar_id` is set), an account can't be connected twice (`provider` and `lower(account_name)`), and the sync functions also queue accounts that only block times or still hold written events; going down keeps the account that takes appointments, else the oldest, and forgets the others (events written stay in their calendars). `0023` adds `owner_lines` and `calls.owner_id`; going down removes every owner's phone and PIN. `0024` adds `email_messages` and `email_rules`; going down removes every customer email and rule. `0025` adds `plans`, with the four price levels, and `subscriptions`; going down removes which plan each business is on. `0026` adds `user_sessions.admin_until`, `platform_access_log`, and the functions `platform_businesses` and `platform_change_plan`; going down removes the access log. `0027` adds `tenants.plan_required`, the payment columns of `subscriptions`, `billing_accounts`, `extra_minute_charges` and `queue_billing_checks`, and `platform_businesses` now says who pays; going down forgets who pays for what, so cancel at the provider first. `0028` adds `plans.more_businesses`. `0029` adds `payment_accounts`, `payment_links`, `invoice_payments` and the functions that find a business from a payment link or the provider's account; going down removes the record of card payments. `0030` adds `plans.automations`, `automations`, `automation_runs` and `queue_automations`; going down removes every automation and its history, and what they made stays, marked as made by a person. `0034` adds `plans.supplies`, `suppliers`, `supplies`, `supply_orders`, `supply_order_lines` and `queue_supplies`; going down removes every supplier, supply and order. `0037` adds 15 rows to `industry_templates` and more to the first two; going down turns the industry of a business that used one of the 15 into `general`, and the business keeps everything else. `0038` lets `platform_change_plan` change everything a plan includes; going down it changes only price, minutes, chats and the daily limit again, and the plans stay as they are. `0039` (Phase 5) adds `overdue_outbox_events`, which only counts. `0040` adds `second_steps`, `recovery_codes`, `invitations`, `email_tokens.new_email` and `plans.colleagues`. `0041` adds `tenants.suspended_at`, `erase_after` and `renewal_stopped`, `queue_erasures` and `erase_business`, and has the claim, the sweeps and the overdue count pass over closed businesses; going down turns a deleted account into a disabled one and an operator's suspension in the log into a view. `0042` adds `terms_agreements`; going down forgets who agreed to what. `0043` adds `setup_steps`, `phone_numbers.bought` and `bought_numbers`; going down turns a number being bought into a released one, so look at Twilio for any left over. `0044` adds `forget_finished_work` and the turn-taking in `claim_outbox_events`.

### Global

| Table | Columns beyond id and timestamps |
|---|---|
| `users` | `email` citext unique, `password_hash`, `full_name`, `email_verified_at`, `status` |
| `user_sessions` | `user_id`, `token_hash` unique, `expires_at`, `last_seen_at`, `revoked_at`, `ip_prefix`, `user_agent` |
| `email_tokens` | `user_id`, `purpose` (verify, reset, change), `token_hash` unique, `expires_at`, `consumed_at`, `new_email` (exactly for a change) |
| `second_steps` | `user_id` unique, `sealed_key` (AES-256-GCM, bound to the person), `confirmed_at` (signing in asks for a code once set), `last_step` (the time step of the last code used). Added in `0040` |
| `recovery_codes` | `user_id`, `code_hash` (SHA-256 of about 59 random bits), unique together; `used_at`. Added in `0040` |
| `terms_agreements` | `user_id`, `version`, unique together; `created_at` is when. Deleted with the account. Added in `0042` |
| `tenants` | `name`, `status` (onboarding, active, suspended, deleting), `suspended_at`, `erase_after` (exactly while deleting), `renewal_stopped` (we stopped its plan renewing because it closed, so we start it again), `is_demo`. RLS on `id` |
| `industry_templates` | `key` unique, `name`, `content` jsonb (`summary`, `greeting`, `services`, `faqs` as question texts, and optionally `intake`, `style`, `emergency`, `buffer_minutes`, `booking_days_ahead`, `automations`), `version`. Seventeen since `0037`. Read-only to `vea_app`; changed by migration. Holds no prices or answers |
| `platform_spend` | `day` (UTC) unique, `cost_micros` across all businesses. Says nothing about any one of them |
| `plans` | The price levels: `key` unique, `name`, `position`, `price_cents` (a month, USD), `call_minutes`, `chats`, `extra_minute_cents` (none exactly when the plan has no call minutes), `daily_ai_limit_micros` (a safety limit), `more_businesses` (whether its owner may add another; `0028`), `automations` (whether it runs them; `0030`), `supplies` (whether it has supplies and orders; `0034`), `newsletter_emails` (how many a month; 0: none; `0031`), `colleagues` (whether other people can be invited, and open the business; `0040`). Added in `0025`. Read-only to `vea_app` |
| `platform_access_log` | What the operator did on the admin page: `user_id`, `action` (unlock, list, view, set_plan, change_plan, resume_newsletters, suspend, reinstate), `business_id`, `reason` (always there but for the first two), `changes`. Append-only for `vea_app`. Global because it covers every business; `business_id` is a note of which one, not a way to reach it. Added in `0026` |
| `webhook_events` | `provider`, `event_key` (e.g. `voice:` and the call id); unique together. Written before the business is known, so it holds only the provider's id. `vea_app` may insert and read only |

### Tenant-owned (RLS)

| Table | Columns beyond id, tenant_id and timestamps |
|---|---|
| `memberships` | `user_id`, `role`, `status`; unique (`tenant_id`, `user_id`) |
| `invitations` | Someone asked to join: `email`, unique within the business; `role` (admin, member); `token_hash` of the link last emailed, null until it is sent; `expires_at`; `invited_by`. Deleted once accepted or taken back, which the audit log keeps. Added in `0040` |
| `business_profiles` | `legal_name`, `display_name`, `industry_key`, `phone`, `email`, `website`, `address` jsonb, `timezone`, `description`, `service_areas` text[], `policies` jsonb, `emergency_procedure`, `call_transcript_days` (1 to 365, default 90), `email_silent_calls` (default false), `briefing_at` (04:00 to 12:00, null for no briefing), `buffer_minutes` (0 to 240, default 0), `booking_days_ahead` (1 to 365, default 30), `version`; one per tenant |
| `business_hours` | `weekday` (0 is Monday), `opens_at`, `closes_at`; several rows per day allowed. Closing at or before opening means the next day, so 00:00 to 00:00 is open all day |
| `business_closures` | `starts_on`, `ends_on`, `reason` |
| `services` | `name`, `description`, `price_type` (fixed, starting_at, hourly, per_unit, tiered, quote_only), `price_minor`, `unit_name` (what per_unit and tiered count), `minimum_minor` (per_unit only), `price_tiers` jsonb (tiered only: 1 to 10 bands of `up_to` and `price_minor`), `currency`, `duration_minutes`, `is_quotable`, `active`. `CHECK`s require a price unless `quote_only` or tiered, a unit exactly for the sized types, and bands exactly for tiered; unique (`tenant_id`, `lower(name)`) so one name never has two prices |
| `faqs` | `question`, `answer`, `search` tsvector, `active`. A `CHECK` refuses an active question with no answer |
| `assistants` | `name`, `voice_gender`, `voice_accent`, `speaking_rate`, `personality`, `language`, `communication_style`, `greeting`, `difficult_customer_instructions`, `intake_questions` (up to 10), `active` (not used yet), `version`; one per tenant, created with the business |
| `assistant_permissions` | `assistant_id`, `tool_key`, `mode` (allow, ask, deny); unique per tool |
| `conversations` | `channel` (dashboard, phone, sms, email), `user_id` (none for a call), `title`, `busy_until` (one reply at a time; expires by itself after a crash) |
| `messages` | `conversation_id`, `sequence`, `role`, `content` jsonb (provider blocks kept intact), `stop_reason`; unique (`conversation_id`, `sequence`). `vea_app` may insert and read only |
| `usage_events` | `provider`, `model`, `metric`, `quantity`, `unit_cost_micros`, `cost_micros`, `source_type`, `source_id`, `occurred_at`; append-only |
| `tenant_spend` | `day` (UTC), `cost_micros`, including amounts held for calls in progress; unique per day |
| `subscriptions` | The plan a business is on: `plan_key`, `started_at` (monthly periods run from it, in UTC); one per business, and no row means no plan. Added in `0025`. Usage is counted from `calls` and `messages`, never stored. Since `0027` also a copy of the provider's record: `status` (active, past_due, ended), `past_due_since`, `provider_subscription_id` (none for a plan the operator gave), `price_cents` (what this business pays), the period, `ends_at`, `next_plan_key`, and the owner's `extra_minutes_cap` |
| `billing_accounts` | The business's customer number at the payment provider, one each. No card details. Never changed by `vea_app`. Added in `0027` |
| `extra_minute_charges` | One for each paid period that ended, on the terms of that moment: `included_minutes`, `cap`, `minute_cents`, `status` (pending, charged, nothing), `extra_minutes`, `provider_item_id`; unique (`tenant_id`, `provider_subscription_id`, `period_starts_at`), so a period is charged once. Added in `0027` |
| `payment_accounts` | The business's own account at the payment provider, one for each `mode` (mock, test, live): `account_id`, `submitted`, `ready`, `enabled`. Found from a signed notice through `tenant_for_payment_account`. Added in `0029` |
| `payment_links` | The unguessable token in an invoice's payment address, one per invoice, never changed. Found through `invoice_for_payment_link`. Added in `0029` |
| `invoice_payments` | One for each payment page opened: `session_id` (unique), `status` (open, processing, paid, expired), `amount_cents`, `fee_cents` (the site's share), `refunded_cents`, `disputed` (the bank has the money), `dispute` (asked, open, waiting, lost, won) and `answer_by` (both added in `0045`), `unexpected` (paid after the invoice was closed), `paid_at`. A copy of the provider's record, with no card details. Never deleted by `vea_app`. Added in `0029` |
| `outbox_events` | `kind`, `payload`, `dedupe_key`, `status`, `attempts`, `available_at`, `locked_until`, `last_error`; unique (`tenant_id`, `kind`, `dedupe_key`). `tenant_id` is null for account email only; a separate insert-only policy lets `vea_app` add those rows, and only the claim function reads them |
| `customers` | `display_name` (unknown until given), `source` (phone, manual), `address`, `merged_into_id`. A merged customer keeps its row, empty, pointing at the one it became; it can't point at itself |
| `customer_notes` | `customer_id`, `body` (1 to 2,000 characters), `written_by`. The owner's own: only `services/customers.py` reads them, never the assistant (a test checks this) |
| `document_settings` | One per business: `accent_color`, `logo` (a PNG the server made, at most 1 MB) and `logo_type`, `tax_label`, `tax_rate_bp`, `quote_valid_days`, `payment_terms_days`, `footer`, `next_quote_number`, `next_invoice_number`. Issuing locks this row, so numbers have no gaps. No DELETE grant |
| `billing_documents` | Quotes and invoices: `kind`, `status` (draft, issued, then accepted or declined for quotes, paid or void for invoices), `number` (set exactly when issued; unique per tenant and kind), `source` (manual, assistant), `customer_id`, `quote_id` (an invoice's quote), `call_id`, `currency`, `tax_label`, `tax_rate_bp`, `notes`, `subtotal_cents`, `tax_cents`, `total_cents` (a check keeps total = subtotal + tax), `issued_on`, `valid_until`, `due_on`, `paid_on`, `closed_at`, `created_by`, `issued_by`. At most one quote per call. DELETE is granted for drafts, which the service checks |
| `document_lines` | `document_id` (deleted with its draft), `position`, `description`, `quantity` (2 decimals), `unit_price_cents`, `line_total_cents`, `service_id`, `price_exception` (not taken unchanged from a stored price) |
| `knowledge_documents` | An uploaded file, kept in the database: `title`, `filename`, `content_type` (PDF, plain text, Markdown), `size_bytes` (up to 10 MB; a check keeps it equal to the stored bytes), `content` (loaded only when the file is downloaded), `sha256` (unique per tenant: the same file once), `page_count`, `character_count`, `chunk_count`, `active`, `uploaded_by`. The service limits a business to 100 files and 200 MB |
| `knowledge_chunks` | A passage of up to 2,000 characters: `document_id` (deleted with it), `position`, `page`, `text`, `search` (generated `tsvector`, GIN index), `embedding` (`real[]` of 1,024, set with `embedding_model`, or neither), and `embedding_bits` (generated `bit(1024)` of the signs, by `sign_bits`). **No `pgvector`:** the hosted database image doesn't include it. Meaning search takes the 50 nearest by differing bits, then orders them by the exact product; measured at about 2 ms for 5,000 passages. Read by `queue_missing_embeddings` through its own `vea_owner` SELECT policy, which returns only document ids |
| `calendar_connections` | The owner's own calendar accounts, up to five a business (checked while holding the business's accounts), each once. `provider` (apple, google, microsoft, mock), `account_name`, `credentials` (the app-specific password or the OAuth tokens, sealed with AES-GCM under a key derived from `CALENDAR_CREDENTIALS_KEY`, and bound to this business and row, so a copied value won't open), `write_calendar_id`/`write_calendar_name` (where appointments go; on at most one account a business), `busy_calendar_ids` (up to 20), `last_synced_at`, `problem` and `problem_at`, `sync_lease_until` (one sync at a time across all of a business's accounts), `connected_by`. Read by `request_calendar_sync` and `queue_calendar_syncs` through their own `vea_owner` SELECT policy; they write only ids to the outbox |
| `calendar_busy_times` | When the owner's own calendar is busy: `connection_id` (deleted with it), `starts_at`, `ends_at`. Times only, never titles or details. Replaced by each sync, for one day back to the booking window ahead |
| `calendar_event_links` | An appointment as written to the owner's calendar: `appointment_id` (unique per tenant, so in one account at a time: a new account writes it only once the old one has removed it), `connection_id`, `calendar_id`, `event_id`, `etag`, and the `starts_at`/`ends_at` written there. `pushed_version` is the appointment's `updated_at` when last written: newer means the app changed it since; different times there mean the owner moved it. The sync functions read it through a `vea_owner` SELECT policy, to find accounts still holding events |
| `document_sends` | One email of a document: `to_email`, `message`, `status` (queued, sent), `requested_by`, `sent_at`. No DELETE grant |
| `appointments` | `title`, `notes`, `customer_id`, `service_id`, `call_id`, `starts_at`, `ends_at`, `held_until` (end plus the buffer at booking), `status` (pending, confirmed, declined, cancelled), `source` (assistant, manual), `created_by`, `decided_by`, `decided_at`. An exclusion constraint refuses two pending or confirmed appointments of one tenant whose `[starts_at, held_until)` overlap. No DELETE grant |
| `email_messages` | An email to a customer: `category` (owner, assistant, appointment_confirmed, appointment_changed, appointment_reminder, payment_link, automation), `status` (draft, queued, sent, discarded), `to_email`, `address_from_caller`, `subject`, `body`, `customer_id`, `appointment_id`, `call_id`, `held_reason`, `created_by`, `approved_by`, `approved_at`, `sent_at`. A check refuses an assistant's email that is queued or sent with no `approved_by`. No DELETE grant |
| `email_rules` | One per category made from appointments: `mode` (off, draft, send). No row means off. No DELETE grant |
| `tasks` | `title`, `notes`, `customer_id`, `call_id` (unique per tenant: one task per call), `source` (call, manual, automation), `due_at`, `remind_at`, `reminded_at` (set when the reminder for the current `remind_at` was sent; cleared when it changes), `done_at`, `created_by` |
| `automations` | `name`, `enabled`, `trigger`, `wait_hours`, the schedule (`every`, `at_time`, `weekday`, `month_day`; all in the business's time zone) and its `next_run_at`, `customer_id` (only for one on a schedule), `action` (add_task, email_customer, prepare_document), `settings` jsonb (what the action needs, checked by the service), `created_by`, `updated_by`. Added in `0030` |
| `automation_runs` | One for each event and automation: `event_key`, unique (`tenant_id`, `automation_id`, `event_key`), so an event runs once. `subject_id` (what happened, of the kind the trigger names; no foreign key, checked when it runs), `depth` (how many automations led to it: at most 3, or 4 when `stopped`), `status` (waiting, done, skipped, failed, stopped), `note`, `due_at`, `finished_at`, `customer_id`, `made_id`. Deleted with its automation. Added in `0030` |
| `suppliers` | Who the business buys from: `name`, `order_by` (email, phone, online; a check wants the matching contact), `email`, `phone`, `website`, `account_number` (the business's own with them), `notes`. Added in `0034` |
| `supplies` | What it buys, services included: `supplier_id` (deleted with it), `name`, `quantity`, `unit`, `link`, and for one on a schedule `every` (week, month), `every_count`, `starts_on` (the day the owner chose, which the others are counted from) and `next_on`. `queue_supplies` reads `next_on` across businesses. Added in `0034` |
| `supply_orders` | `supplier_id` (none once the supplier is deleted) and `supplier_name`, `source` (manual, schedule), `status` (draft, queued, ordered, failed, discarded), `note`, and, set only by approval, `order_by`, `contact`, `subject`, `body`, `approved_by`, `approved_at`, `ordered_at`. A check refuses any order past draft that no one approved. Added in `0034` |
| `supply_order_lines` | `order_id`, `position`, `supply_id` (none if it isn't on the list, or no longer), `name`, `quantity`, `unit`, `link`: copies, so a later change to the list changes no order. Added in `0034` |
| `quickbooks_connections` | One per tenant: `mode` (mock, sandbox, live), `company_id`, `company_name`, `credentials` (sealed; none once disconnected), `item_id`, `connected_at`, `connected_by`, `last_sent_at`, `problem`, `lease_until` (a job has it). Added in `0035` |
| `quickbooks_customers` | `customer_id` and its `quickbooks_id`, so nobody is added twice. Emptied when another company is connected. Added in `0035` |
| `quickbooks_invoices` | One for each invoice issued while connected: `document_id` (unique), `status` (waiting, sent, failed), `quickbooks_id`, `payment_id`, `problem`, `problem_code`, `refusals`. Added in `0035` |
| `zapier_connections` | One per tenant: `key_hash` (unique), `key_ending`, `created_by`, `last_used_at`. `tenant_for_zapier_key` (`SECURITY DEFINER`) finds the tenant for a hash. Added in `0035` |
| `zapier_hooks` | One for each Zap that is on: `connection_id` (deleted with it), `event`, `target_url`, `last_sent_at`. Added in `0035` |
| `call_consents` | One for each phone number that agreed to calls or wants none: `number` (unique), `status` (agreed, ended), `how`, `timezone`, `agreed_at`, `recorded_by`, `ended_at`, `ended_by` (customer, business). Never deleted. Added in `0036` |
| `outbound_rules` | One per tenant: `starts_at`, `ends_at` (the database refuses anything outside 08:00 to 20:00), `weekends`, `daily_most` (1 to 50). Added in `0036` |
| `outbound_calls` | `customer_id`, `number`, `purpose` (appointment, invoice, information, other), `objective` and when it was checked, `appointment_id`, `document_id`, `status`, `reason`, who approved it and when, `due_at`, `dialled_at`, `provider_call_id`, `call_id`. One open call per number. Past waiting, a row must name its approver. Never deleted. Added in `0036` |
| `newsletter_subscriptions` | Who agreed: `email`, unique per tenant, `token` (in their unsubscribe link, unique), `status` (agreed, ended), `how`, `agreed_at`, `recorded_by` (none when they came back themselves), `ended_at`, `ended_by` (customer, business, bounce, complaint; the last two since `0033`). No DELETE grant. `subscription_for_unsubscribe_link` (`SECURITY DEFINER`) finds the tenant and row for a token. Added in `0031` |
| `newsletters` | `kind` (newsletter, flyer), `status` (draft, sending, sent), `subject`, `heading`, `body`, `button_label`, `button_url`, `picture` (JPEG) and `picture_text`, `files_token` (in its pictures' addresses, unique), `created_by`, `approved_by`, `approved_at`, `finished_at`. A check refuses one that is sending or sent without an approval. `newsletter_for_files` (`SECURITY DEFINER`) finds it for a token. Added in `0031` |
| `newsletter_sends` | One for each person a newsletter was approved for: `newsletter_id`, `subscription_id`, `batch`, `status` (queued, sent, skipped, failed, stopped), `sent_at`, `outcome` (bounced, blocked, complained; `0033`). Queued and sent ones count towards the plan's month. No DELETE grant. Added in `0031` |
| `newsletter_pauses` | A business whose newsletters are stopped: `reason` (bounces, complaints), `emails` and `harmed` (how many were looked at, and how many of those), `lifted_at`. One in force per tenant. No DELETE grant. `platform_businesses` says which businesses have one. Added in `0033` |
| `leads` | `customer_id`, `call_id` (unique per tenant: one lead per call), `title`, `stage` (new, contacted, quoted, won, lost), `source` (call, manual), `estimated_value_cents` (0 to $1,000,000, entered only by the owner), `closed_at` (set exactly when won or lost). The app may not delete leads: they are closed as lost |
| `customer_contacts` | `customer_id`, `kind` (phone, email), `value` (E.164 or lower-case email); unique (`tenant_id`, `kind`, `value`), so one number is one customer per business. A call finding its customer, the owner adding a number and a merge moving one all take the same advisory lock on the number, so a call arriving during a merge lands on the kept record |
| `calls` | `phone_number_id`, `customer_id` (none if the number was withheld), `conversation_id` (what was said), `provider_call_id` unique per tenant, `direction`, `from_number`, `status` (ringing, in_progress, completed, failed), `ended_at`, `duration_seconds` (the whole call when Twilio gives no figure), `transcript_expires_at`, `transcript_erased_at`, `owner_notified_at`, `transfer_status` (requested, answered, unanswered), `screened_as_spam`, `caller_name_kept_at` (the owner kept the customer although the caller gave another name), `fallback` (message_mode: Claude failed and the assistant's script took a message; speech: the live connection failed and Twilio's speech recognition took one). Kept when the transcript is erased |
| `answering_rules` | One per business, created on first save; until then the defaults apply. `transfer_number` (the owner's phone, E.164), `transfer_when` (never, emergency, open_hours, always; anything but never needs a number), `after_hours` (answer, message_only), `screen_spam`, `blocked_numbers` (up to 200), `own_number` (the business's existing number, E.164) and `forwarding` (none, all, unanswered; anything but none needs the number), `version`. Owner only, in the API |
| `owner_lines` | The phone and PIN with which one owner calls their own assistant: one per owner, and each phone once per business. `phone` (E.164), `pin_hash` (Argon2id), `wrong_tries` (0 to 5 in a row; at 5 the line is locked until a new PIN is set). Deleted with the membership. A call opened with the PIN has `calls.owner_id` |
| `call_summaries` | One per call, never changed: `source` (claude, mock, silent for a caller who said nothing, unavailable when Claude failed three times or the spending limit was reached), `caller_name`, `reason`, `summary`, `message`, `answers` jsonb, `urgent`. Kept when the transcript is erased: it is the caller's message to the business |
| `approval_requests` | What only the owner can decide, from a call's summary: `kind` (booking, quote, callback, price_exception, other), `details`, `status` (pending, approved, declined), `decided_by`, `decided_at`. Deciding comes with the dashboard pages |
| `phone_numbers` | `e164`, `provider`, `provider_sid`, `label`, `bought` (by the app, not connected by the operator), `status` (buying, active, released, failed). Partial unique indexes let one business hold a number, and a business hold one bought number. `bought_numbers` (`SECURITY DEFINER`) returns how many the whole site holds, and nothing else. Released, never deleted. `tenant_for_number` reads it through a `SELECT` policy for `vea_owner` |
| `setup_steps` | `step`, unique per tenant, `choice` (done, later). Only what the owner said; the rest is read from the other tables. Added in `0043` |
| `audit_log` | `actor_type`, `actor_id`, `action`, `target_type`, `target_id`, `changes` jsonb, `request_id`; `vea_app` may insert and read only |

## 4. Later tables

| Phase | Tables |
|---|---|
| 2 | `consent_records`, `service_requests`, `notifications` |
| 3 | `email_threads` (reading an inbox, P7), `knowledge_sources` (websites) |
| 4 | `promo_codes`, `feature_flags`, `support_requests` |

Key future constraints:

- **No double booking:** an exclusion constraint on `appointments` over tenant, resource and time range, including buffers. The database decides, even when two calls race.
- **No duplicate customers:** unique normalised phone and email per tenant in `customer_contacts`; merging keeps an audit record.
- **Webhooks run once:** unique (`provider`, `provider_event_id`).
- **Revenue and lead value stay apart:** paid amounts come only from invoices, and until payments are taken (Phase 4) only as "marked paid by you". `estimated_value_cents` on leads is never added to them.

## 5. Retention and deletion

**A business.** Its owner's deletion sets `deleting` and `erase_after`, 30 days on. After that, `erase_business(id)` deletes its rows from every
table that has a `tenant_id`, found in the catalog, then the business itself, in one statement. It refuses any other business and any earlier
time, and row security binds it too. A new table is therefore erased without further work; `tests/everything.py` needs a row of it, or
`test_everything_is_erased_and_nothing_of_anyone_else` fails.

**A person.** Their `users` row stays, so that what they did still points somewhere, with no name, address or usable password and `status`
`deleted`. Sessions, email tokens, second step, recovery codes and memberships are deleted.

**What remains after erasing a business:** the operator's `platform_access_log` (its id and the operator's reasons, no name), rows in backups
until those expire (35 days in the second copy; Railway's own by its schedule), and records at the providers (see ARCHITECTURE 7i). The privacy policy must state
this. Which payment records must be kept, and where, waits for the accountant.
