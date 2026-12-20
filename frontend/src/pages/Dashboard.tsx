import { useQuery } from "@tanstack/react-query";
import { ChevronRight, Circle, CircleCheck } from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";
import { Loading } from "../components/Status";
import { SystemStatus } from "../components/SystemStatus";
import { useBusiness } from "../hooks/useBusiness";
import type { DashboardSummary } from "../services/api";
import { MorningBriefing } from "./MorningBriefing";
import { formatCents as money, formatCost, formatMoney } from "../services/money";

const openings = { open: "Open now", closed: "Closed now", not_set: "Not set" } as const;

const metrics: Record<DashboardSummary["not_available"][number]["metric"], string> = {
  calls_today: "Calls today",
  calls_answered: "Calls answered",
  calls_missed: "Missed calls",
  new_prospects: "New prospects",
  awaiting_approval: "Waiting for your approval",
  phone_minutes: "Phone minutes used",
  appointments: "Upcoming appointments",
  important_emails: "Important unread emails",
  pending_tasks: "Pending tasks",
  outstanding_invoices: "Outstanding invoices",
  revenue: "Revenue received",
  estimated_lead_value: "Estimated value of leads",
  time_saved: "Estimated time saved",
};

const when = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const count = (n: number, noun: string) => `${n} ${noun}${n === 1 ? "" : "s"}`;

export function Dashboard() {
  const { api, key, business } = useBusiness();
  const summary = useQuery({ queryKey: [...key, "dashboard"], queryFn: () => api.get<DashboardSummary>("/dashboard/summary") });
  return (
    <div className="max-w-6xl">
      <h1 className="text-2xl font-semibold">Dashboard</h1>
      <p className="mt-1 mb-8 break-words text-muted">{business.name}</p>
      {summary.data ? <Overview data={summary.data} /> : <Loading error={summary.error} retry={summary.refetch} />}
      <SystemStatus />
    </div>
  );
}

function Overview({ data }: { data: DashboardSummary }) {
  const { knowledge, spending } = data;
  return (
    <>
      {data.briefing && <MorningBriefing briefing={data.briefing} />}
      <dl className={`grid grid-cols-1 gap-4 sm:grid-cols-2 ${spending ? "xl:grid-cols-4" : "xl:grid-cols-3"}`}>
        <Figure label="Opening hours" value={openings[data.opening]} note="In your business’s time zone" />
        <Figure label="Prices it can give" value={knowledge.prices} note={`From ${count(knowledge.services, "service")} switched on`} />
        <Figure label="Your test conversations today" value={data.conversations_today} note="Started under Try it" />
        {spending && (
          <Figure label="Assistant cost today" value={formatCost(spending.used_micros)}
            note={`Stops at ${formatCost(spending.limit_micros)}. Resets at midnight UTC`} />
        )}
      </dl>
      {data.calls && <CallFigures calls={data.calls} />}
      {data.appointments && <AppointmentFigures appointments={data.appointments} />}
      {data.invoices && <InvoiceFigures invoices={data.invoices} />}
      {data.tasks && <TaskFigures tasks={data.tasks} />}
      {data.leads && <LeadFigures leads={data.leads} />}
      <div className="mt-8 grid grid-cols-1 items-start gap-8 lg:grid-cols-2">
        <Readiness data={data} />
        <Recent conversations={data.recent_conversations} />
      </div>
      <Later items={data.not_available} />
    </>
  );
}

function CallFigures({ calls }: { calls: NonNullable<DashboardSummary["calls"]> }) {
  return (
    <section aria-labelledby="calls-today" className="mt-8">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="calls-today" className="font-medium">Calls today</h2>
        <Link to="/calls" className="shrink-0 text-sm font-medium text-accent underline">Call History</Link>
      </div>
      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <Figure label="Calls" value={calls.today}
          note={`${calls.completed} finished${calls.failed ? `, ${calls.failed} with a technical problem` : ""}${calls.spam ? `, ${calls.spam} ended as spam` : ""}`} />
        <Figure label="Phone minutes" value={calls.minutes} note="From the calls’ lengths" />
        <Figure label="New customers" value={calls.new_customers} note="First call today" />
        <Figure label="Waiting for your decision" value={<Link to="/messages" className="hover:text-accent">{calls.awaiting_decision}</Link>} note="From any day" />
      </dl>
    </section>
  );
}

function AppointmentFigures({ appointments }: { appointments: NonNullable<DashboardSummary["appointments"]> }) {
  return (
    <section aria-labelledby="appointments-now" className="mt-8">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="appointments-now" className="font-medium">Appointments</h2>
        <Link to="/calendar" className="shrink-0 text-sm font-medium text-accent underline">Calendar</Link>
      </div>
      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Figure label="Waiting for your approval" value={appointments.waiting} note="Held by the assistant on calls" />
        <Figure label="Later today" value={appointments.today} note="Confirmed, in your business’s time zone" />
        <Figure label="Next 7 days" value={appointments.next_7_days} note="Confirmed" />
      </dl>
    </section>
  );
}

function amounts(list: { currency: string; cents: number }[]) {
  return list.length === 0 ? formatMoney(0, "USD") : list.map((a) => formatMoney(a.cents, a.currency)).join(" + ");
}

function InvoiceFigures({ invoices }: { invoices: NonNullable<DashboardSummary["invoices"]> }) {
  return (
    <section aria-labelledby="invoices-now" className="mt-8">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="invoices-now" className="font-medium">Quotes and invoices</h2>
        <Link to="/quotes" className="shrink-0 text-sm font-medium text-accent underline">Quotes and Invoices</Link>
      </div>
      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Figure label="Outstanding invoices" value={invoices.outstanding}
          note={`${amounts(invoices.outstanding_amounts)}${invoices.overdue ? `, ${invoices.overdue} past due` : ""}`} />
        <Figure label="Marked paid, last 30 days" value={amounts(invoices.paid_last_30_days)}
          note="As you recorded them. Not revenue: payments aren’t taken in the app yet" />
        <Figure label="Quotes to check" value={invoices.quotes_to_check} note="Drafted by the assistant on calls" />
      </dl>
    </section>
  );
}

function TaskFigures({ tasks }: { tasks: NonNullable<DashboardSummary["tasks"]> }) {
  return (
    <section aria-labelledby="tasks-now" className="mt-8">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="tasks-now" className="font-medium">Tasks</h2>
        <Link to="/tasks" className="shrink-0 text-sm font-medium text-accent underline">Tasks and Reminders</Link>
      </div>
      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-3">
        <Figure label="To do" value={tasks.open} note="Not done yet" />
        <Figure label="Overdue" value={tasks.overdue} note="Past their due time" />
        <Figure label="Due later today" value={tasks.due_today} note="In your business’s time zone" />
      </dl>
    </section>
  );
}

/** The owner's own estimates, shown apart from revenue and never added to it. */
function LeadFigures({ leads }: { leads: NonNullable<DashboardSummary["leads"]> }) {
  return (
    <section aria-labelledby="leads-now" className="mt-8">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="leads-now" className="font-medium">Leads</h2>
        <Link to="/leads" className="shrink-0 text-sm font-medium text-accent underline">Leads</Link>
      </div>
      <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-3">
        <Figure label="Open leads" value={leads.open} note="New, contacted or quoted" />
        <Figure label="Estimated value of open leads" value={money(leads.estimated_value_cents)}
          note={`Your own estimates, not revenue${leads.without_estimate ? `. ${leads.without_estimate} without an estimate` : ""}`} />
        <Figure label="Won" value={leads.won_last_30_days} note="In the last 30 days" />
      </dl>
    </section>
  );
}

function Figure({ label, value, note }: { label: string; value: ReactNode; note: string }) {
  return (
    <div className="flex flex-col rounded-lg border border-line bg-surface p-5">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-2 text-2xl font-semibold tabular-nums">{value}</dd>
      <dd className="mt-1 text-sm text-muted">{note}</dd>
    </div>
  );
}

function Readiness({ data: { knowledge, recent_conversations } }: { data: DashboardSummary }) {
  const { canEdit } = useBusiness();
  const steps = [
    { done: knowledge.services > 0, label: "Switch on your services", to: "/knowledge" },
    { done: knowledge.prices > 0, label: "Add a price the assistant may give", to: "/knowledge" },
    { done: knowledge.has_hours, label: "Set your opening hours", to: "/settings/hours" },
    { done: knowledge.has_contact, label: "Add a phone number or email", to: "/settings/business" },
    { done: knowledge.answers > 0, label: "Answer a common question", to: "/knowledge/faqs" },
    { done: recent_conversations.length > 0, label: "Try a conversation", to: "/assistant/chat" },
  ];
  const done = steps.filter((step) => step.done).length;
  return (
    <section aria-labelledby="readiness">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="readiness" className="font-medium">Get your assistant ready</h2>
        <p className="shrink-0 text-sm text-muted">{done} of {steps.length} done</p>
      </div>
      <ul className="rounded-lg border border-line bg-surface px-5 py-1">
        {steps.map(({ done, label, to }) => (
          <li key={label} className="border-b border-line last:border-0">
            <Link to={to} className="flex min-h-12 items-center gap-3 py-2 hover:text-accent">
              {done ? <CircleCheck size={18} className="shrink-0 text-good" aria-hidden /> : <Circle size={18} className="shrink-0 text-muted" aria-hidden />}
              <span className={`min-w-0 flex-1 ${done ? "text-muted" : ""}`}>{label}<span className="sr-only">{done ? ", done" : ", to do"}</span></span>
              <ChevronRight size={16} className="shrink-0 text-muted" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
      {knowledge.suggestions > 0 && (
        <p className="mt-3 text-sm text-muted">
          {knowledge.suggestions === 1 ? "1 service or question is" : `${knowledge.suggestions} services and questions are`} switched off.
          The assistant doesn’t use {knowledge.suggestions === 1 ? "it" : "them"}.
        </p>
      )}
      {!canEdit && <p className="mt-3 text-sm text-muted">Only an owner or admin can change these settings.</p>}
    </section>
  );
}

function Recent({ conversations }: { conversations: DashboardSummary["recent_conversations"] }) {
  return (
    <section aria-labelledby="recent">
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 id="recent" className="font-medium">Your recent test conversations</h2>
        <Link to="/assistant/chat" className="shrink-0 text-sm font-medium text-accent underline">Try it</Link>
      </div>
      {conversations.length === 0 ? (
        <p className="rounded-lg border border-line bg-surface p-5 text-muted">None yet. Ask what a customer might ask and see how it answers.</p>
      ) : (
        <ul className="rounded-lg border border-line bg-surface px-5 py-1">
          {conversations.map(({ id, title, updated_at }) => (
            <li key={id} className="border-b border-line last:border-0">
              <Link to={`/assistant/chat?c=${id}`} className="flex min-h-12 items-center gap-4 py-2 hover:text-accent">
                <span className="min-w-0 flex-1 truncate">{title}</span>
                <time dateTime={updated_at} className="shrink-0 text-sm text-muted">{when.format(new Date(updated_at))}</time>
              </Link>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}

/** Figures that don't exist yet, without numbers: a zero would say that nobody called. */
function Later({ items }: { items: DashboardSummary["not_available"] }) {
  const phases = [...new Set(items.map((item) => item.phase))].sort();
  return (
    <section aria-labelledby="later" className="mt-10">
      <h2 id="later" className="font-medium">Not built yet</h2>
      <p className="mt-1 mb-4 text-sm text-muted">These figures will appear here when the part that records them is built.</p>
      <div className="grid grid-cols-1 gap-6 sm:grid-cols-2 lg:grid-cols-3">
        {phases.map((phase) => (
          <div key={phase}>
            <h3 className="mb-2 text-sm font-medium">Phase {phase}</h3>
            <ul className="space-y-1 text-sm text-muted">
              {items.filter((item) => item.phase === phase).map(({ metric }) => <li key={metric}>{metrics[metric]}</li>)}
            </ul>
          </div>
        ))}
      </div>
    </section>
  );
}
