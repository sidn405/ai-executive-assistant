"""Years of made-up records for one business, so that its pages have something to be slow about."""

from uuid import UUID

from sqlalchemy import text

from app.database import Database

CUSTOMERS, CALLS, TURNS = 5_000, 10_000, 8

PEOPLE = """(SELECT id, row_number() OVER (ORDER BY id) AS n FROM customers
  WHERE display_name LIKE 'Sample Customer %') people"""
TALKS = """(SELECT id, created_at, row_number() OVER (ORDER BY id) AS n FROM conversations
  WHERE title LIKE 'Sample %') talks"""
STATEMENTS = (
    """INSERT INTO customers (tenant_id, display_name, source, created_at)
       SELECT TENANT, 'Sample Customer ' || i, 'phone', now() - i * interval '3 hours'
       FROM generate_series(1, :customers) i""",
    """INSERT INTO customer_contacts (tenant_id, customer_id, kind, value)
       SELECT TENANT, id, 'phone', '+1312' || lpad(n::text, 7, '0') FROM PEOPLE
       UNION ALL
       SELECT TENANT, id, 'email', 'sample' || n || '@example.com' FROM PEOPLE""",
    """INSERT INTO conversations (tenant_id, channel, title, created_at, updated_at)
       SELECT TENANT, 'phone', 'Sample ' || i, now() - i * interval '2 hours',
              now() - i * interval '2 hours'
       FROM generate_series(1, :calls) i""",
    """INSERT INTO messages (tenant_id, conversation_id, sequence, role, content)
       SELECT TENANT, id, s, CASE WHEN s % 2 = 1 THEN 'user' ELSE 'assistant' END,
              jsonb_build_array(jsonb_build_object('type', 'text', 'text', repeat('words ', 30)))
       FROM TALKS, generate_series(1, :turns) s""",
    """INSERT INTO calls (tenant_id, phone_number_id, customer_id, conversation_id,
         provider_call_id, from_number, status, ended_at, duration_seconds,
         transcript_expires_at, created_at)
       SELECT TENANT, (SELECT id FROM phone_numbers LIMIT 1), people.id, talks.id,
              'CA' || md5(talks.id::text), '+1312' || lpad(people.n::text, 7, '0'), 'completed',
              talks.created_at + interval '2 minutes',
              120, now() + interval '30 days', talks.created_at
       FROM TALKS JOIN PEOPLE ON people.n = 1 + talks.n % :customers""",
    """INSERT INTO call_summaries (tenant_id, call_id, source, caller_name, reason, summary)
       SELECT TENANT, id, 'mock', 'Sample', 'Sample reason', repeat('A sample summary. ', 10)
       FROM calls WHERE status = 'completed'""",
    """INSERT INTO approval_requests (tenant_id, call_id, customer_id, kind, details, status)
       SELECT TENANT, id, customer_id, 'callback', 'Sample request',
              CASE WHEN row_number() OVER () % 20 = 0 THEN 'pending' ELSE 'approved' END
       FROM calls WHERE status = 'completed'""",
    """INSERT INTO leads (tenant_id, customer_id, title, source, stage, closed_at)
       SELECT TENANT, id, 'Sample lead ' || n, 'manual',
              CASE WHEN n % 4 = 0 THEN 'new' ELSE 'won' END,
              CASE WHEN n % 4 = 0 THEN NULL ELSE now() END
       FROM PEOPLE""",
    """INSERT INTO tasks (tenant_id, title, customer_id, source, due_at, done_at)
       SELECT TENANT, 'Sample task ' || n, id, 'manual', now() - n * interval '1 hour',
              CASE WHEN n % 10 = 0 THEN NULL ELSE now() END
       FROM PEOPLE""",
    """INSERT INTO appointments (tenant_id, title, customer_id, starts_at, ends_at, held_until,
         status, source)
       SELECT TENANT, 'Sample visit', id, at, at + interval '1 hour', at + interval '1 hour',
              'confirmed', 'manual'
       FROM PEOPLE, LATERAL (
         SELECT date_trunc('hour', now()) + interval '300 days' - n * interval '2 hours' AS at
       ) times""",
    """INSERT INTO email_messages (tenant_id, category, status, to_email, subject, body,
         customer_id, sent_at)
       SELECT TENANT, 'owner', 'sent', 'sample' || n || '@example.com', 'Sample',
              repeat('words ', 60),
              id, now()
       FROM PEOPLE""",
    """INSERT INTO billing_documents (tenant_id, kind, status, number, customer_id, tax_label,
         tax_rate_bp, subtotal_cents, total_cents, issued_on, due_on)
       SELECT TENANT, 'invoice', 'issued', 100000 + n, id, 'Sales tax', 0, 12000, 12000,
              current_date, current_date + 14
       FROM PEOPLE""",
)


async def plant_history(database: Database, tenant_id: str) -> None:
    values = {"t": UUID(tenant_id), "customers": CUSTOMERS, "calls": CALLS, "turns": TURNS}
    async with database.tenant_session(UUID(tenant_id)) as session:
        for statement in STATEMENTS:
            query = text(
                statement.replace("PEOPLE", PEOPLE)
                .replace("TALKS", TALKS)
                .replace("TENANT", "CAST(:t AS uuid)")
            )
            used = {k: v for k, v in values.items() if k in query._bindparams}
            await session.execute(query, used)
