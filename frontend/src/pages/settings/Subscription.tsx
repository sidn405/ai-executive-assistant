import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Field, FormError, SaveBar, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Subscription as Found } from "../../services/api";
import { formatCents } from "../../services/money";
import { quiet as outlined } from "../customers/Customers";

type Plan = Found["plans"][number];

// Periods are kept in UTC, so their dates are shown in it.
const day = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric", timeZone: "UTC" });
const date = (at: string) => day.format(new Date(at));
const number = (n: number) => n.toLocaleString("en-US");
const main = "min-h-11 rounded-md bg-accent px-4 font-medium text-surface disabled:opacity-60";

export function Subscription() {
  const { business } = useBusiness();
  return (
    <div className="max-w-5xl">
      <h1 className="mb-6 text-2xl font-semibold">Subscription and Billing</h1>
      {business.role === "member" ? <p className="text-muted">Only an owner or admin can see the plan and its usage.</p> : <Board owner={business.role === "owner"} />}
    </div>
  );
}

function Board({ owner }: { owner: boolean }) {
  const { api, key } = useBusiness();
  const client = useQueryClient();
  const queryKey = [...key, "subscription"];
  const found = useQuery({ queryKey, queryFn: () => api.get<Found>("/subscription") });
  const [params, setParams] = useSearchParams();
  // A question asked earlier may be answered later, with what was true before.
  const keep = (now: Found) => { void client.cancelQueries({ queryKey }).then(() => client.setQueryData(queryKey, now)); };

  // Back from the payment page. The provider can take a moment, so it is asked a few times.
  const confirm = useMutation({
    mutationFn: async () => {
      const now = await api.post<Found>("/subscription/refresh", {});
      if (!now.pays) throw new Error("Your payment hasn’t been confirmed yet. If you paid, check again in a minute.");
      return now;
    },
    retry: 4, retryDelay: 1500,
    onSuccess: (now) => { keep(now); setParams({}, { replace: true }); },
  });
  const paid = params.has("paid") && owner;
  const { mutate } = confirm;
  useEffect(() => { if (paid) mutate(); }, [paid, mutate]);

  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { plan, usage, pays } = found.data;
  return (
    <div className="space-y-8">
      <Notices found={found.data} />
      <div role="status">{confirm.isPending && <p className="text-muted">Confirming your payment…</p>}{confirm.isSuccess && <p className="text-good">Thank you. Your plan has started.</p>}</div>
      {confirm.error && <div><FormError error={confirm.error} /><button type="button" className={outlined} onClick={() => mutate()}>Check again</button></div>}
      <section aria-labelledby="your-plan" className="rounded-lg border border-line bg-surface p-5">
        <h2 id="your-plan" className="text-lg font-semibold">{plan ? `${plan.name} plan` : "No plan yet"}</h2>
        <p className="mt-1 mb-5 text-muted">{describe(found.data)}</p>
        <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
          <Used label="Call minutes" used={usage.call_minutes} included={plan?.call_minutes} note={minutesNote(found.data)} />
          <Used label="Chats with your assistant" used={usage.chats} included={plan?.chats}
            note={plan && usage.chats >= plan.chats ? "All used. Chatting starts again next period. Calls are not affected." : "Questions you ask from the dashboard."} />
        </div>
        {pays && owner && <Manage found={found.data} keep={keep} />}
      </section>
      {owner && plan !== null && plan.call_minutes > 0 && found.data.standing !== "ended" && <Limit key={String(found.data.extra_minutes_cap)} found={found.data} keep={keep} />}
      <Plans found={found.data} owner={owner} keep={keep} />
    </div>
  );
}

function Notices({ found }: { found: Found }) {
  const { standing, payments, works_until } = found;
  const text = {
    ok: undefined,
    plan_needed: "Choose a plan to start using your assistant. Until then, callers can only leave a message.",
    past_due: `Your last payment was declined. Everything works until ${works_until ? date(works_until) : "soon"}. Then live call answering and chats pause until it goes through.`,
    unpaid: "Your payment still hasn’t gone through, so live call answering and chats are paused. Callers can leave a message. Update your card to turn them back on.",
    ended: "Your subscription has ended. Callers can leave a message, and your records are kept. Choose a plan to start again.",
  }[standing];
  return (
    <>
      {payments === "mock" && <p className="rounded-lg border border-line p-4 text-sm text-warn">Practice payments: no card is asked for and nothing is charged.</p>}
      {payments === "test" && <p className="rounded-lg border border-line p-4 text-sm text-warn">Payments are in test mode. No real money is taken, and real cards don’t work.</p>}
      {text && <p className="rounded-lg border border-line bg-surface p-4 font-medium text-warn">{text}</p>}
    </>
  );
}

function describe({ plan, usage, pays, price_cents, ends_at, next_plan, plans, standing }: Found) {
  const period = `runs from ${date(usage.starts_at)} to ${date(usage.ends_at)}.`;
  if (!plan) return `${standing === "ok" ? "Your assistant works as usual, within the site’s daily safety limit. " : ""}Usage below ${period}`;
  if (standing === "ended") return `It ended${ends_at ? ` on ${date(ends_at)}` : ""}.`;
  if (!pays) return `You aren’t charged for this plan. This period ${period}`;
  const price = `${formatCents(price_cents ?? plan.price_cents)} a month. This period ${period}`;
  if (ends_at) return `${price} Your subscription ends on ${date(ends_at)} and won’t renew.`;
  const next = plans.find((p) => p.key === next_plan);
  if (next) return `${price} You move to ${next.name} on ${date(usage.ends_at)}.`;
  return `${price} It renews on ${date(usage.ends_at)}.`;
}

function minutesNote({ plan, usage, pays, extra_minutes_cap: cap }: Found) {
  if (!plan) return "The total length of your calls.";
  if (!plan.call_minutes) return "Your plan has no phone answering. If a number is already connected, callers are asked to leave a message.";
  const extra = usage.call_minutes - plan.call_minutes;
  if (extra <= 0) return "The total length of your calls.";
  const over = `${number(extra)} over your allowance.`;
  if (cap !== null && extra >= cap) return `${over} You’ve reached your limit, so callers are asked to leave a message.`;
  if (!pays) return `${over} Calls are still answered, and you aren’t charged for extra minutes.`;
  return `${over} Calls are still answered. So far that adds ${formatCents(extra * (plan.extra_minute_cents ?? 0))} to your next bill.`;
}

function Manage({ found, keep }: { found: Found; keep: (now: Found) => void }) {
  const { api } = useBusiness();
  const [asking, setAsking] = useState(false);
  const portal = useMutation({
    mutationFn: () => api.post<{ url: string }>("/subscription/portal", {}),
    onSuccess: ({ url }) => window.location.assign(url),
  });
  const cancel = useMutation({
    mutationFn: (what: "cancel" | "resume") => api.post<Found>(`/subscription/${what}`, {}),
    onSuccess: (now) => { keep(now); setAsking(false); },
  });
  const late = found.standing === "past_due" || found.standing === "unpaid";
  return (
    <div className="mt-6 border-t border-line pt-5">
      <FormError error={portal.error ?? cancel.error} />
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={late ? main : outlined} disabled={portal.isPending} onClick={() => portal.mutate()}>{late ? "Update your card" : "Card and invoices"}</button>
        {found.ends_at ? (
          <button type="button" className={main} disabled={cancel.isPending} onClick={() => cancel.mutate("resume")}>Keep my subscription</button>
        ) : !asking && <button type="button" className={textButton} onClick={() => setAsking(true)}>Cancel subscription</button>}
      </div>
      {asking && !found.ends_at && (
        <div role="group" aria-label="Cancel subscription" className="mt-4">
          <p className="mb-3">Your plan keeps working until {date(found.usage.ends_at)}. After that, callers can only leave a message. Your records are kept, and any extra call minutes are billed at the end.</p>
          <div className="flex flex-wrap gap-3">
            <button type="button" className={outlined} disabled={cancel.isPending} onClick={() => cancel.mutate("cancel")}>Cancel at the end of the period</button>
            <button type="button" className={textButton} onClick={() => setAsking(false)}>Go back</button>
          </div>
        </div>
      )}
    </div>
  );
}

function Limit({ found, keep }: { found: Found; keep: (now: Found) => void }) {
  const { api } = useBusiness();
  const [minutes, setMinutes] = useState(found.extra_minutes_cap === null ? "" : String(found.extra_minutes_cap));
  const cents = found.plan?.extra_minute_cents ?? 0;
  const save = useMutation({
    mutationFn: () => api.put<Found>("/subscription/extra-minutes-cap", { minutes: minutes === "" ? null : Number(minutes) }),
    onSuccess: keep,
  });
  const most = minutes !== "" && found.pays ? ` That is at most ${formatCents(Number(minutes) * cents)} a period.` : "";
  return (
    <section aria-labelledby="limit" className="rounded-lg border border-line bg-surface p-5">
      <h2 id="limit" className="font-medium">Limit on extra minutes</h2>
      <p className="mt-1 mb-4 text-muted">
        Calls past your allowance are still answered{found.pays && `, at ${formatCents(cents)} a minute`}. Once a limit is reached, callers are asked to leave a message until the next period.
      </p>
      <form className="max-w-sm" onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
        <FormError error={save.error} />
        <Field label="Extra minutes allowed each period" name="minutes" type="number" min={0} max={100000} step={1} required={false} value={minutes}
          onChange={(e) => setMinutes(e.target.value)} hint={`Leave empty for no limit.${most}`} />
        <SaveBar pending={save.isPending} saved={save.isSuccess}>Save limit</SaveBar>
      </form>
    </section>
  );
}

function Plans({ found, owner, keep }: { found: Found; owner: boolean; keep: (now: Found) => void }) {
  const [chosen, setChosen] = useState<string>();
  const { plan, plans, pays, payments, standing, ends_at, next_plan } = found;
  const place = plans.findIndex((p) => p.key === plan?.key);
  const why = payments === "off" ? "Paying for a plan here isn’t available yet, and nothing is charged."
    : !owner ? "Only an owner can choose or change the plan."
    : !pays ? "Paid monthly on our payment provider’s secure page. You can cancel at any time."
    : standing !== "ok" ? "Update your card before changing plan."
    : ends_at ? "To change plan, keep your subscription first."
    : next_plan ? "A smaller plan is waiting to start. To choose another, keep your current plan first."
    : "A bigger plan starts right away and you pay the difference for the rest of the period. A smaller one starts next period.";
  const open = owner && payments !== "off" && (!pays || (standing === "ok" && !ends_at));

  function offer(p: Plan, index: number) {
    if (!open) return undefined;
    if (!pays) return `Choose ${p.name}`;
    if (p.key === plan?.key) return next_plan ? `Keep ${p.name}` : undefined;
    if (next_plan) return undefined;
    return index > place ? `Upgrade to ${p.name}` : `Move down to ${p.name}`;
  }
  return (
    <section aria-labelledby="plans">
      <h2 id="plans" className="font-medium">Plans</h2>
      <p className="mt-1 mb-4 text-muted">{why} <Link to="/refunds" className="text-accent underline">Refunds and cancelling</Link></p>
      <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {plans.map((p, index) => {
          const action = offer(p, index);
          const mine = p.key === plan?.key && standing !== "ended";
          return (
            <li key={p.key} className={`flex flex-col rounded-lg border bg-surface p-5 ${mine ? "border-accent" : "border-line"}`}>
              <h3 className="font-medium">{p.name}</h3>
              {mine && <p className="text-sm font-medium text-accent">Your plan</p>}
              {p.key === next_plan && <p className="text-sm font-medium text-accent">Starts next period</p>}
              <p className="mt-2 mb-3"><span className="text-2xl font-semibold tabular-nums">{formatCents(p.price_cents)}</span> <span className="text-sm text-muted">a month</span></p>
              <ul className="mb-4 space-y-1 text-sm">
                <li>{p.call_minutes ? `${number(p.call_minutes)} call minutes` : "No phone answering"}</li>
                {p.extra_minute_cents !== null && <li>{formatCents(p.extra_minute_cents)} for each extra minute</li>}
                <li>{number(p.chats)} chats with your assistant</li>
                {p.colleagues && <li>Invite colleagues, each with their own sign-in</li>}
                {p.newsletter_emails > 0 && <li>Newsletters and flyers: {number(p.newsletter_emails)} emails a month</li>}
                {p.automations && <li>Automations that email, add tasks and prepare documents for you</li>}
                {p.supplies && <li>Supply lists and recurring orders, each approved by you</li>}
                {p.outbound_calls && <li>Calls to customers who agreed to them, each approved by you</li>}
                {p.quickbooks && <li>Invoices copied to your QuickBooks</li>}
                {p.zapier && <li>Zapier, to connect other apps you use</li>}
                {p.more_businesses && <li>Add more businesses, each on its own plan</li>}
              </ul>
              {action && chosen !== p.key && <button type="button" className={`mt-auto ${pays && index < place ? outlined : main}`} onClick={() => setChosen(p.key)}>{action}</button>}
              {action && chosen === p.key && (
                <Confirm plan={p} found={found} bigger={index > place} close={() => setChosen(undefined)} done={(now) => { keep(now); setChosen(undefined); }} />
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function Confirm({ plan, found, bigger, close, done }: { plan: Plan; found: Found; bigger: boolean; close: () => void; done: (now: Found) => void }) {
  const { api, key } = useBusiness();
  const { pays, usage } = found;
  const upgrading = pays && bigger;
  const cost = useQuery({
    queryKey: [...key, "upgrade-cost", plan.key], enabled: upgrading, gcTime: 0, staleTime: 0, retry: false,
    queryFn: () => api.post<{ due_now_cents: number }>("/subscription/upgrade-cost", { plan: plan.key }),
  });
  const go = useMutation({
    mutationFn: async () => {
      if (pays) return done(await api.post<Found>("/subscription/change", { plan: plan.key }));
      const { url } = await api.post<{ url: string }>("/subscription/checkout", { plan: plan.key });
      window.location.assign(url);
    },
  });
  const price = `${formatCents(plan.price_cents)} a month`;
  const text = !pays ? `${price}, renewing each month until you cancel.${plan.extra_minute_cents !== null ? ` Extra call minutes are ${formatCents(plan.extra_minute_cents)} each; you can set a limit.` : " Callers can only leave a message."}`
    : plan.key === found.plan?.key ? `You stay on ${plan.name}, and nothing changes.`
    : !bigger ? `${plan.name} starts on ${date(usage.ends_at)}, at ${price}. Until then you keep ${found.plan?.name}.${plan.call_minutes ? "" : " It has no phone answering: callers can only leave a message."}${found.plan?.colleagues && !plan.colleagues ? " Colleagues you invited can’t open the business while you’re on it; owners still can." : ""}`
    : cost.data ? `You pay ${formatCents(cost.data.due_now_cents)} now for the rest of this period, then ${price}.`
    : cost.error ? "" : "Working out the difference…";
  return (
    <div role="group" aria-label={plan.name} className="mt-auto border-t border-line pt-3">
      <FormError error={go.error ?? cost.error} />
      <p className="mb-3 text-sm" aria-live="polite">{text}</p>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className={main} disabled={go.isPending || (upgrading && !cost.data)} onClick={() => go.mutate()}>
          {go.isPending ? "One moment…" : !pays ? "Go to payment" : upgrading ? "Pay and upgrade" : "Confirm"}
        </button>
        <button type="button" className={textButton} onClick={close}>Go back</button>
      </div>
    </div>
  );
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
