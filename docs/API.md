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

## Phase 1 endpoints

| Method and path | Access | Purpose |
|---|---|---|
| `POST /auth/register` | Public | Create account, send verification email |
| `POST /auth/verify-email` | Public | Consume verification token. Needs the password, and signs in |
| `POST /auth/resend-verification` | Public | Uniform response |
| `POST /auth/login` | Public | Start session |
| `POST /auth/logout` | User | Revoke current session |
| `POST /auth/forgot-password` | Public | Uniform response |
| `POST /auth/reset-password` | Public | Consume token, revoke all sessions |
| `GET /auth/me` | User | User and memberships |
| `GET /auth/sessions`, `DELETE /auth/sessions/{id}` | User | Review and revoke sessions |
| `POST /tenants` | Verified user | Create a business, become its owner |
| `GET`, `PATCH /business-profile` | Member / admin | Business details, policies, hours and closures. `hours` and `closures` replace the whole list |
| `GET`, `POST /services`; `PATCH`, `DELETE /services/{id}` | Member / admin | Offerings and approved prices. Names are unique within a business |
| `GET`, `POST /faqs`; `PATCH`, `DELETE /faqs/{id}` | Member / admin | Approved answers. One without an answer cannot be active |
| `GET`, `PATCH /assistant` | Member / admin | Name, personality, language, greeting, voice preferences. `opening` is the greeting as customers get it |
| `GET`, `PUT /assistant/permissions` | Owner | Allow, ask or deny per tool. `modes` lists the choices its risk class leaves open. `PUT` replaces all; a tool left out returns to its default |
| `GET /industry-templates` | User | Suggested defaults |
| `GET`, `POST /conversations` | Member | Text conversations |
| `GET /conversations/{id}/messages` | Member | History |
| `POST /conversations/{id}/messages` | Member | Send; reply streams as server-sent events |
| `GET /dashboard/summary` | Member | Live counts. Unbuilt features return `not_available`, never zero or sample data |
| `GET /audit-log` | Owner | Tenant audit trail |
| `GET /dev/outbox` | Local only | Emails the mock mailer held back. Does not exist in deployed environments |
| `GET /health/live`, `GET /health/ready` | Public | Process and dependency health |

Streaming events: `message.start`, `text.delta`, `tool.started`, `tool.finished`, `approval.requested`, `message.end`, `error`.

## Later phases

| Phase | Resources |
|---|---|
| 2 | `/webhooks/twilio/voice`, `/webhooks/twilio/status`, `/webhooks/twilio/connect-action`, `WSS /telephony/relay`, `/calls`, `/phone-numbers`, `/customers`, `/notifications`, `/approvals` |
| 3 | `/leads`, `/appointments`, `/tasks`, `/emails`, `/integrations/{provider}/connect` and `/callback`, `/knowledge/documents`, `/documents`, `/invoices` |
| 4 | `/automations`, `/outbound-calls`, `/billing/checkout`, `/billing/portal`, `/webhooks/stripe`, `/usage`, `/platform-admin/*` |
