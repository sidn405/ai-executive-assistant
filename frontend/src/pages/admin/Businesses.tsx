import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Field, FormError, SaveBar, Select, textButton } from "../../components/Form";
import { api, type AdminBoard, type AdminBusiness } from "../../services/api";
import { formatCents, formatCost } from "../../services/money";

type Listed = AdminBoard["businesses"][number];

const utcDay = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
const utcMonth = new Intl.DateTimeFormat("en-US", { month: "long", year: "numeric", timeZone: "UTC" });
export const number = (n: number) => n.toLocaleString("en-US");
const of = (used: number, included: number | undefined) => included === undefined ? number(used) : `${number(used)} of ${number(included)}`;

const paying = (b: Listed) => b.pays && b.plan_status !== "ended";
const paymentNotes = { off: "Payments are off", mock: "Practice payments", test: "Test mode: no real money", live: "Real payments" };
const closed: Record<string, string | undefined> = { suspended: "Suspended", deleting: "Being deleted" };
const problems = { active: undefined, past_due: "Payment declined", ended: "Ended" };

export function Businesses({ board }: { board: AdminBoard }) {
  const [chosen, setChosen] = useState<Listed>();
  const [search, setSearch] = useState("");
  if (chosen) return <Business key={chosen.id} listed={chosen} board={board} back={() => setChosen(undefined)} />;

  const real = board.businesses.filter((b) => !b.is_demo);
  const month = board.businesses.reduce((sum, b) => sum + b.month_cost_micros, 0);
  const shown = board.businesses.filter((b) => b.name.toLowerCase().includes(search.trim().toLowerCase()));
  return (
    <>
      <dl className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Figure label="Businesses" value={number(real.length)} note={`${number(board.businesses.length - real.length)} demo not counted`} />
        <Figure label="Paying" value={number(real.filter(paying).length)} note={`${number(real.filter((b) => b.plan_key && !b.pays).length)} on a plan you gave. ${paymentNotes[board.payments]}`} />
        <Figure label="Claude cost this month" value={formatCost(month)} note="All businesses, demos included" />
        <Figure label="Claude cost today" value={formatCost(board.spent_today_micros)} note={`The site stops at ${formatCost(board.daily_limit_micros)} a day`} />
      </dl>
      <div className="max-w-sm"><Field label="Find a business" name="search" type="search" required={false} value={search} onChange={(e) => setSearch(e.target.value)} /></div>
      {shown.length === 0 ? <p className="text-muted">No business matches.</p> : (
        <div className="overflow-x-auto rounded-lg border border-line bg-surface" tabIndex={0} role="region" aria-label="Businesses">
          <table className="w-full min-w-[46rem] text-left text-sm">
            <thead className="border-b border-line text-muted">
              <tr>{["Business", "Plan", "Call minutes", "Chats", "Claude cost", "Joined"].map((h) => <th key={h} scope="col" className="px-4 py-3 font-medium">{h}</th>)}</tr>
            </thead>
            <tbody>
              {shown.map((b) => {
                const plan = board.plans.find((p) => p.key === b.plan_key);
                return (
                  <tr key={b.id} className="border-b border-line last:border-0">
                    <th scope="row" className="px-4 font-medium">
                      <button type="button" className={`${textButton} text-left`} onClick={() => setChosen(b)}>{b.name}</button>
                      {b.is_demo && <span className="ml-2 text-xs text-warn">Demo</span>}
                      {closed[b.status] && <span className="block pb-2 text-xs text-bad">{closed[b.status]}</span>}
                      {b.newsletters_paused && <span className="block pb-2 text-xs text-bad">Newsletters paused</span>}
                    </th>
                    <td className="px-4">{plan?.name ?? <span className="text-muted">No plan</span>}{b.plan_status && problems[b.plan_status] && <span className="block text-xs text-warn">{problems[b.plan_status]}</span>}</td>
                    <td className="px-4 tabular-nums">{of(b.call_minutes, plan?.call_minutes)}</td>
                    <td className="px-4 tabular-nums">{of(b.chats, plan?.chats)}</td>
                    <td className="px-4 tabular-nums">{formatCost(b.month_cost_micros)}</td>
                    <td className="px-4 whitespace-nowrap">{utcDay.format(new Date(b.created_at))}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-3 text-sm text-muted">Minutes and chats are for each business’s current period. Costs are Claude’s for this calendar month; phone, email and hosting aren’t tracked here.</p>
      {!board.newsletter_tracking && <p className="mt-3 text-sm text-warn">Bounced newsletters and spam complaints aren’t being reported to this site yet, so no business is ever paused for them. It needs RESEND_WEBHOOK_SECRET.</p>}
    </>
  );
}

function Figure({ label, value, note }: { label: string; value: string; note: string }) {
  return (
    <div className="rounded-lg border border-line bg-surface p-4">
      <dt className="text-sm text-muted">{label}</dt>
      <dd className="mt-1 text-2xl font-semibold tabular-nums">{value}</dd>
      <dd className="mt-1 text-sm text-muted">{note}</dd>
    </div>
  );
}

function Business({ listed, board, back }: { listed: Listed; board: AdminBoard; back: () => void }) {
  const [reason, setReason] = useState("");
  const open = useMutation({
    mutationFn: (why: string) => api.post<AdminBusiness>(`/platform-admin/businesses/${listed.id}/view`, { reason: why }),
    gcTime: 0,
  });
  return (
    <div className="max-w-3xl">
      <button type="button" className={textButton} onClick={back}>All businesses</button>
      <h2 className="mt-2 mb-5 text-xl font-semibold">{listed.name}{listed.is_demo && <span className="ml-2 text-sm font-medium text-warn">Demo</span>}</h2>
      {open.data ? <Opened found={open.data} board={board} reason={reason} reload={() => open.mutate(reason)} error={open.error} /> : (
        <form className="rounded-lg border border-line bg-surface p-5" onSubmit={(event) => {
          event.preventDefault();
          open.mutate(reason);
        }}>
          <FormError error={open.error} />
          <h3 className="mb-1 font-medium">Manage this business</h3>
          <p className="mb-4 text-muted">See its owners and usage, change its plan, or suspend it.</p>
          <Field label="Reason" name="reason" minLength={5} maxLength={200} value={reason} onChange={(e) => setReason(e.target.value)}
            hint="A few words, such as “Owner asked about a bill”. Saved in the access log, which can’t be edited." />
          <button type="submit" disabled={open.isPending} className="min-h-11 rounded-md bg-accent px-5 font-medium text-surface disabled:opacity-60">
            {open.isPending ? "Opening…" : "Continue"}
          </button>
        </form>
      )}
    </div>
  );
}

const actions: Record<string, string> = {
  "subscription.set_plan": "Plan changed",
  "newsletter.resume": "Newsletters turned back on",
  "business.suspend": "Suspended",
  "business.reinstate": "Suspension ended",
  "phone_number.connect": "Phone number connected",
  "phone_number.move": "Phone number moved to a new web address",
  "phone_number.release": "Phone number released",
};

function Opened({ found, board, reason, reload, error }: { found: AdminBusiness; board: AdminBoard; reason: string; reload: () => void; error: Error | null }) {
  const client = useQueryClient();
  const [why, setWhy] = useState(reason);
  const [plan, setPlan] = useState(found.plan?.key ?? "");
  const save = useMutation({
    mutationFn: () => api.put(`/platform-admin/businesses/${found.id}/plan`, { plan: plan || null, reason: why }),
    onSuccess: () => { reload(); void client.invalidateQueries({ queryKey: ["admin"] }); },
  });
  const picked = board.plans.find((p) => p.key === plan);
  const { usage } = found;
  return (
    <div className="space-y-6">
      <FormError error={error} />
      <section aria-label="Details" className="rounded-lg border border-line bg-surface p-5">
        <dl className="grid grid-cols-1 gap-4 sm:grid-cols-2">
          <Item label={found.owners.length === 1 ? "Owner" : "Owners"}>
            {found.owners.length ? found.owners.map((o) => <span key={o.email} className="block break-words">{o.full_name}, {o.email}</span>) : "None"}
          </Item>
          <Item label="Joined">{utcDay.format(new Date(found.created_at))}</Item>
          <Item label="Phone numbers">{found.numbers.length ? found.numbers.map((n) => `ending ${n}`).join(", ") : "None connected"}</Item>
          <Item label="This period">{utcDay.format(new Date(usage.starts_at))} to {utcDay.format(new Date(usage.ends_at))}</Item>
          <Item label="Call minutes">{of(usage.call_minutes, found.plan?.call_minutes)}</Item>
          <Item label="Chats">{of(usage.chats, found.plan?.chats)}</Item>
        </dl>
        <p className="mt-4 text-sm text-muted">Customers, calls, messages and emails are never shown here.</p>
      </section>
      {found.erase_after && <p className="rounded-lg border border-bad bg-surface p-5">Its owner is deleting this business. Everything in it is erased on {utcDay.format(new Date(found.erase_after))}, unless they choose to keep it before then.</p>}
      <Suspension id={found.id} since={found.suspended_at} reload={reload} />
      {found.newsletter_pause && <Paused id={found.id} pause={found.newsletter_pause} reload={reload} />}
      <section aria-labelledby="change-plan" className="rounded-lg border border-line bg-surface p-5">
        <h3 id="change-plan" className="mb-4 font-medium">Change the plan</h3>
        {found.pays ? <p className="text-muted">This business pays for its {found.plan?.name} plan, so only its owner can change or cancel it.</p> : <form onSubmit={(event) => { event.preventDefault(); save.mutate(); }}>
          <FormError error={save.error} />
          <Select label="Plan" name="plan" value={plan} onChange={(e) => setPlan(e.target.value)}
            options={[{ value: "", label: "No plan" }, ...board.plans.map((p) => ({ value: p.key, label: `${p.name}, ${formatCents(p.price_cents)} a month` }))]} />
          {picked?.call_minutes === 0 && found.numbers.length > 0 && (
            <p className="mb-4 text-sm text-warn">{picked.name} has no phone answering. Callers will be asked to leave a message.</p>
          )}
          <Field label="Reason for the change" name="reason" minLength={5} maxLength={200} value={why} onChange={(e) => setWhy(e.target.value)} />
          <p className="text-sm text-muted">Takes effect at once and is free for the business. The owner isn’t told.</p>
          <SaveBar pending={save.isPending} saved={save.isSuccess}>Change plan</SaveBar>
        </form>}
      </section>
      <section aria-labelledby="costs" className="rounded-lg border border-line bg-surface p-5">
        <h3 id="costs" className="mb-3 font-medium">Claude’s cost by month</h3>
        {found.costs.length === 0 ? <p className="text-muted">Nothing yet.</p> : (
          <ul className="divide-y divide-line">
            {found.costs.map((c) => <li key={c.month} className="flex justify-between py-2"><span>{utcMonth.format(new Date(c.month))}</span><span className="tabular-nums">{formatCost(c.cost_micros)}</span></li>)}
          </ul>
        )}
      </section>
      <section aria-labelledby="changes" className="rounded-lg border border-line bg-surface p-5">
        <h3 id="changes" className="mb-3 font-medium">Changes made for this business</h3>
        {found.changes.length === 0 ? <p className="text-muted">None.</p> : (
          <ul className="space-y-3">
            {found.changes.map((c) => <li key={c.at + c.action}><span className="block">{actions[c.action] ?? c.action}</span><span className="text-sm text-muted">{utcDay.format(new Date(c.at))}{c.reason && `. ${c.reason}`}</span></li>)}
          </ul>
        )}
      </section>
    </div>
  );
}

function Paused({ id, pause, reload }: { id: string; pause: NonNullable<AdminBusiness["newsletter_pause"]>; reload: () => void }) {
  const client = useQueryClient();
  const [why, setWhy] = useState("");
  const resume = useMutation({
    mutationFn: () => api.post(`/platform-admin/businesses/${id}/resume-newsletters`, { reason: why }),
    onSuccess: () => { reload(); void client.invalidateQueries({ queryKey: ["admin"] }); },
  });
  return (
    <section aria-labelledby="paused" className="rounded-lg border border-bad bg-surface p-5">
      <h3 id="paused" className="mb-2 font-medium text-bad">Newsletters paused</h3>
      <p className="mb-4">Since {utcDay.format(new Date(pause.created_at))}: {number(pause.harmed)} of {number(pause.emails)} emails {pause.reason === "bounces" ? "came back because the address doesn’t work" : "were marked as spam"}. Ask the owner how those people agreed before you turn them back on.</p>
      <form onSubmit={(event) => { event.preventDefault(); resume.mutate(); }}>
        <FormError error={resume.error} />
        <Field label="Why it’s safe to turn them back on" name="resume-reason" minLength={5} maxLength={200} value={why} onChange={(e) => setWhy(e.target.value)} />
        <button type="submit" disabled={resume.isPending} className="min-h-11 rounded-md bg-accent px-5 font-medium text-surface disabled:opacity-60">{resume.isPending ? "One moment…" : "Turn newsletters back on"}</button>
      </form>
    </section>
  );
}

function Suspension({ id, since, reload }: { id: string; since: string | null; reload: () => void }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [why, setWhy] = useState("");
  const change = useMutation({
    mutationFn: () => api.post(`/platform-admin/businesses/${id}/${since ? "reinstate" : "suspend"}`, { reason: why }),
    onSuccess: () => { setOpen(false); setWhy(""); reload(); void client.invalidateQueries({ queryKey: ["admin"] }); },
  });
  return (
    <section aria-labelledby="suspension" className={`rounded-lg border bg-surface p-5 ${since ? "border-bad" : "border-line"}`}>
      <h3 id="suspension" className={`mb-2 font-medium ${since ? "text-bad" : ""}`}>{since ? `Suspended since ${utcDay.format(new Date(since))}` : "Suspend this business"}</h3>
      <p className="text-muted">{since
        ? "Reinstating it lets it work again at once. Emails and other jobs that were waiting are then sent."
        : "Its calls aren’t answered, nothing is sent, its team can’t open it, and its plan won’t renew. Its records are kept."}</p>
      {!open ? <button type="button" className={textButton} onClick={() => { change.reset(); setOpen(true); }}>{since ? "Reinstate" : "Suspend"}</button> : (
        <form className="mt-4" onSubmit={(event) => { event.preventDefault(); change.mutate(); }}>
          <FormError error={change.error} />
          <Field label={since ? "Why it may work again" : "Why it is being suspended"} name="suspension-reason" minLength={5} maxLength={200} value={why} onChange={(e) => setWhy(e.target.value)}
            hint="Its owners are emailed that this happened, but not this reason. Tell them yourself." />
          <div className="flex flex-wrap items-center gap-4">
            <button type="submit" disabled={change.isPending} className={`min-h-11 rounded-md px-5 font-medium text-surface disabled:opacity-60 ${since ? "bg-accent" : "bg-bad"}`}>{change.isPending ? "One moment…" : since ? "Reinstate now" : "Suspend now"}</button>
            <button type="button" className={textButton} onClick={() => setOpen(false)}>Go back</button>
          </div>
        </form>
      )}
    </section>
  );
}

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return <div><dt className="text-sm text-muted">{label}</dt><dd className="mt-0.5">{children}</dd></div>;
}
