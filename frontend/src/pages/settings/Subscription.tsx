import { useQuery } from "@tanstack/react-query";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Subscription as Found } from "../../services/api";
import { formatCents } from "../../services/money";

type Plan = Found["plans"][number];

// Periods are kept in UTC, so their dates are shown in it.
const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric", timeZone: "UTC" });
const number = (n: number) => n.toLocaleString("en-US");

export function Subscription() {
  const { business } = useBusiness();
  return (
    <div className="max-w-5xl">
      <h1 className="mb-6 text-2xl font-semibold">Subscription and Billing</h1>
      {business.role === "member" ? <p className="text-muted">Only an owner or admin can see the plan and its usage.</p> : <Board />}
    </div>
  );
}

function Board() {
  const { api, key } = useBusiness();
  const found = useQuery({ queryKey: [...key, "subscription"], queryFn: () => api.get<Found>("/subscription") });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { plan, usage, plans } = found.data;
  return (
    <div className="space-y-8">
      <section aria-labelledby="your-plan" className="rounded-lg border border-line bg-surface p-5">
        <h2 id="your-plan" className="text-lg font-semibold">{plan ? `${plan.name} plan` : "No plan yet"}</h2>
        <p className="mt-1 mb-5 text-muted">
          {plan ? `${formatCents(plan.price_cents)} a month. ` : "Your assistant works as usual, within the site’s daily safety limit. "}
          {plan ? "This period" : "Usage below"} runs from {day.format(new Date(usage.starts_at))} to {day.format(new Date(usage.ends_at))}.
        </p>
        <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
          <Used label="Call minutes" used={usage.call_minutes} included={plan?.call_minutes} note={minutesNote(plan, usage.call_minutes)} />
          <Used label="Chats with your assistant" used={usage.chats} included={plan?.chats}
            note={plan && usage.chats >= plan.chats ? "All used. Chatting starts again next period. Calls are not affected." : "Questions you ask from the dashboard."} />
        </div>
      </section>
      <section aria-labelledby="plans">
        <h2 id="plans" className="font-medium">Plans</h2>
        <p className="mt-1 mb-4 text-muted">Choosing and paying for a plan here isn’t built yet, and nothing is charged.</p>
        <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          {plans.map((p) => (
            <li key={p.key} className={`rounded-lg border bg-surface p-5 ${p.key === plan?.key ? "border-accent" : "border-line"}`}>
              <h3 className="font-medium">{p.name}</h3>
              {p.key === plan?.key && <p className="text-sm font-medium text-accent">Your plan</p>}
              <p className="mt-2 mb-3"><span className="text-2xl font-semibold tabular-nums">{formatCents(p.price_cents)}</span> <span className="text-sm text-muted">a month</span></p>
              <ul className="space-y-1 text-sm">
                <li>{p.call_minutes ? `${number(p.call_minutes)} call minutes` : "No phone answering"}</li>
                {p.extra_minute_cents !== null && <li>{formatCents(p.extra_minute_cents)} for each extra minute</li>}
                <li>{number(p.chats)} chats with your assistant</li>
              </ul>
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}

function minutesNote(plan: Plan | null, used: number) {
  if (!plan) return "The total length of your calls.";
  if (!plan.call_minutes) return "Your plan has no phone answering. If a number is already connected, callers are asked to leave a message.";
  const extra = used - plan.call_minutes;
  if (extra <= 0) return "The total length of your calls.";
  return `${number(extra)} over your allowance. Calls are still answered, and extra minutes aren’t charged yet.`;
}

function Used({ label, used, included, note }: { label: string; used: number; included: number | undefined; note: string }) {
  const full = included !== undefined && used >= included && included > 0;
  return (
    <div>
      <h3 className="text-sm text-muted">{label}</h3>
      <p className="mt-1 text-2xl font-semibold tabular-nums">
        {number(used)}{included !== undefined && <span className="text-base font-normal text-muted"> of {number(included)}</span>}
      </p>
      {included !== undefined && included > 0 && (
        <div aria-hidden className="mt-2 h-2 overflow-hidden rounded-full bg-line">
          <div className={`h-full rounded-full ${full ? "bg-warn" : "bg-accent"}`} style={{ width: `${Math.min(100, (used / included) * 100)}%` }} />
        </div>
      )}
      <p className={`mt-2 text-sm ${full ? "text-warn" : "text-muted"}`}>{note}</p>
    </div>
  );
}
