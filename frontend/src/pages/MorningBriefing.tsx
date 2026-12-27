import { useId, type ReactNode } from "react";
import { Link } from "react-router";
import { FormError } from "../components/Form";
import { useBusiness, useProfile } from "../hooks/useBusiness";
import type { DashboardSummary } from "../services/api";

type Briefing = NonNullable<DashboardSummary["briefing"]>;

// Every half hour from 4:00 AM to noon, as the server accepts.
const briefingTimes = [
  { value: "", label: "Off" },
  ...Array.from({ length: 17 }, (_, i) => {
    const hour = 4 + Math.floor(i / 2);
    const minute = i % 2 ? "30" : "00";
    return { value: `${String(hour).padStart(2, "0")}:${minute}:00`, label: `${hour}:${minute} ${hour < 12 ? "AM" : "PM"}` };
  }),
];

const longDay = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric", timeZone: "UTC" });
const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** What the morning email says, as it stands now, and when that email goes out. */
export function MorningBriefing({ briefing }: { briefing: Briefing }) {
  const { canEdit } = useBusiness();
  const waiting = [
    { n: briefing.held, text: count(briefing.held, "appointment time held for a caller", "appointment times held for callers"), to: "/calendar" },
    { n: briefing.requests, text: count(briefing.requests, "request from a call", "requests from calls"), to: "/messages" },
    { n: briefing.quotes, text: count(briefing.quotes, "quote the assistant drafted", "quotes the assistant drafted"), to: "/quotes" },
    { n: briefing.orders, text: count(briefing.orders, "supply order"), to: "/supplies" },
    { n: briefing.calls_to_approve, text: count(briefing.calls_to_approve, "call to a customer", "calls to customers"), to: "/outbound" },
  ].filter(({ n }) => n > 0);
  const calls = [
    briefing.messages && `${count(briefing.messages, "caller")} left a message`,
    briefing.new_customers && count(briefing.new_customers, "new customer"),
    briefing.silent && `${count(briefing.silent, "caller")} said nothing`,
    briefing.spam && `${briefing.spam} screened as spam`,
  ].filter(Boolean);
  return (
    <section aria-labelledby="briefing" className="mb-8 rounded-lg border border-line bg-surface p-5">
      <h2 id="briefing" className="text-lg font-semibold">Morning briefing</h2>
      <p className="mb-5 text-sm text-muted">{longDay.format(new Date(`${briefing.day}T00:00:00Z`))}</p>
      <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
        <Part title="Today’s appointments">
          <List items={briefing.appointments} to="/calendar" none="No confirmed appointments today." />
        </Part>
        <Part title="Tasks">
          {briefing.overdue.total + briefing.due_today.total === 0 ? <p className="text-muted">No tasks are due today or overdue.</p> : (
            <>
              {briefing.overdue.total > 0 && <List label="Overdue" items={briefing.overdue} to="/tasks" />}
              {briefing.due_today.total > 0 && <List label="Due today" items={briefing.due_today} to="/tasks" />}
            </>
          )}
        </Part>
        <Part title="Waiting for your decision">
          {waiting.length === 0 ? <p className="text-muted">Nothing is waiting for your decision.</p> : (
            <ul className="space-y-1">
              {waiting.map(({ text, to }) => <li key={to}><Link to={to} className="text-accent underline">{text}</Link></li>)}
            </ul>
          )}
        </Part>
        <Part title="Calls in the last 24 hours">
          {briefing.calls === 0 ? <p className="text-muted">No calls in the last 24 hours.</p> : (
            <>
              <Link to="/calls" className="text-accent underline">{count(briefing.calls, "call")}</Link>
              {calls.length > 0 && <ul className="mt-1 space-y-1">{calls.map((line) => <li key={String(line)}>{line}</li>)}</ul>}
            </>
          )}
        </Part>
      </div>
      {canEdit && <EmailTime />}
    </section>
  );
}

function Part({ title, children }: { title: string; children: ReactNode }) {
  return <div className="min-w-0"><h3 className="mb-2 text-sm font-medium">{title}</h3>{children}</div>;
}

function List({ label, items, to, none }: { label?: string; items: Briefing["appointments"]; to: string; none?: string }) {
  if (items.total === 0) return <p className="text-muted">{none}</p>;
  const more = items.total - items.entries.length;
  return (
    <div className="mb-3 last:mb-0">
      {label && <p className="text-sm text-muted">{label}</p>}
      <ul className="space-y-1">
        {items.entries.map((entry, i) => (
          <li key={i} className="break-words">
            <span className="text-muted">{entry.when}:</span> {entry.title}{entry.customer && ` (${entry.customer})`}
          </li>
        ))}
      </ul>
      {more > 0 && <Link to={to} className="text-sm text-accent underline">and {more} more</Link>}
    </div>
  );
}

function EmailTime() {
  const id = useId();
  const { profile, save } = useProfile();
  const data = profile.data;
  return (
    <div className="mt-6 border-t border-line pt-4">
      <div className="flex flex-wrap items-center gap-3">
        <label htmlFor={id} className="text-sm font-medium">Email this to the owners every day at</label>
        <select id={id} disabled={!data || save.isPending} value={(save.isPending ? save.variables.briefing_at : data?.briefing_at) ?? ""}
          onChange={(event) => data && save.mutate(
            { version: data.version, briefing_at: event.target.value || null },
            { onError: () => void profile.refetch() }, // changed elsewhere: the next try starts from what's stored
          )}
          className="min-h-11 rounded-md border border-line bg-canvas px-3 text-base disabled:opacity-70">
          {!data && <option value="">…</option>}
          {data && briefingTimes.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}
        </select>
        <p role="status" className="text-sm text-good">{save.isSuccess && "Saved"}</p>
      </div>
      <p className="mt-1 text-sm text-muted">In your business’s time zone.</p>
      <FormError error={save.error ?? profile.error} />
    </div>
  );
}
