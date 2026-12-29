import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Checkbox, Field, FormError, SaveBar } from "../../components/Form";
import { api, type AdminBoard } from "../../services/api";
import { formatCents, parsePrice } from "../../services/money";
import { adminKey } from "./Admin";
import { number } from "./Businesses";

type Plan = AdminBoard["plans"][number];

export const extras = {
  more_businesses: "Adding more businesses", automations: "Automations", supplies: "Supplies and orders",
  quickbooks: "QuickBooks", zapier: "Zapier", outbound_calls: "Outbound calls", colleagues: "Inviting colleagues",
} as const;
type Extra = keyof typeof extras;
const every = Object.keys(extras) as Extra[];

export function Plans({ board }: { board: AdminBoard }) {
  const [editing, setEditing] = useState<string>();
  return (
    <ul className="grid grid-cols-1 items-start gap-4 md:grid-cols-2">
      {board.plans.map((plan) => {
        const on = board.businesses.filter((b) => b.plan_key === plan.key && b.plan_status !== "ended").length;
        return (
          <li key={plan.key} className="rounded-lg border border-line bg-surface p-5">
            <div className="flex items-start justify-between gap-3">
              <h2 className="font-medium">{plan.name}</h2>
              <span className="text-sm text-muted">{number(on)} {on === 1 ? "business" : "businesses"}</span>
            </div>
            {editing === plan.key ? <Edit plan={plan} on={on} close={() => setEditing(undefined)} /> : (
              <>
                <p className="mt-2 mb-3"><span className="text-2xl font-semibold tabular-nums">{formatCents(plan.price_cents)}</span> <span className="text-sm text-muted">a month</span></p>
                <ul className="space-y-1 text-sm">
                  <li>{plan.call_minutes ? `${number(plan.call_minutes)} call minutes` : "No phone answering"}</li>
                  {plan.extra_minute_cents !== null && <li>{formatCents(plan.extra_minute_cents)} for each extra minute</li>}
                  <li>{number(plan.chats)} chats</li>
                  <li>{plan.newsletter_emails ? `${number(plan.newsletter_emails)} newsletter emails` : "No newsletters"}</li>
                  {every.filter((name) => plan[name]).map((name) => <li key={name}>{extras[name]}</li>)}
                  <li>Claude stops at {formatCents(plan.daily_ai_limit_micros / 10_000)} a day for each business</li>
                </ul>
                <button type="button" aria-label={`Edit ${plan.name}`} className="mt-3 min-h-11 font-medium text-accent underline" onClick={() => setEditing(plan.key)}>Edit</button>
              </>
            )}
          </li>
        );
      })}
    </ul>
  );
}

const whole = (text: string) => /^\d{1,6}$/.test(text.replaceAll(",", "").trim()) ? Number(text.replaceAll(",", "")) : undefined;
const dollars = (cents: number) => (cents / 100).toFixed(2);

function Edit({ plan, on, close }: { plan: Plan; on: number; close: () => void }) {
  const client = useQueryClient();
  const [minutes, setMinutes] = useState(String(plan.call_minutes));
  const save = useMutation({
    mutationFn: async (form: FormData) => {
      const text = (name: string) => String(form.get(name) ?? "");
      const [price, calls, chats, emails, limit] = [parsePrice(text("price")), whole(minutes), whole(text("chats")), whole(text("emails")), parsePrice(text("limit"))];
      const extra = calls === 0 ? null : parsePrice(text("extra"));
      if (price === undefined || limit === undefined || extra === undefined) throw new Error("Enter amounts like 59.99.");
      if (calls === undefined || chats === undefined || emails === undefined) throw new Error("Enter minutes, chats and emails as whole numbers.");
      await api.put(`/platform-admin/plans/${plan.key}`, {
        price_cents: price, call_minutes: calls, chats, extra_minute_cents: extra, daily_ai_limit_micros: limit * 10_000,
        newsletter_emails: emails, ...Object.fromEntries(every.map((name) => [name, form.has(name)])), reason: text("reason"),
      });
    },
    onSuccess: async () => { await client.invalidateQueries({ queryKey: adminKey }); close(); },
  });
  return (
    <form className="mt-4" onSubmit={(event) => { event.preventDefault(); save.mutate(new FormData(event.currentTarget)); }}>
      <FormError error={save.error} />
      <Field label="Price a month, in US dollars" name="price" inputMode="decimal" defaultValue={dollars(plan.price_cents)} />
      <Field label="Call minutes a month" name="minutes" inputMode="numeric" value={minutes} onChange={(e) => setMinutes(e.target.value)} hint="0 means no phone answering." />
      {whole(minutes) !== 0 && <Field label="Each extra minute, in US dollars" name="extra" inputMode="decimal" defaultValue={dollars(plan.extra_minute_cents ?? 35)} />}
      <Field label="Chats a month" name="chats" inputMode="numeric" defaultValue={String(plan.chats)} />
      <Field label="Newsletter emails a month" name="emails" inputMode="numeric" defaultValue={String(plan.newsletter_emails)} hint="0 means no newsletters or flyers." />
      <fieldset className="mb-4">
        <legend className="text-sm font-medium">Also includes</legend>
        {every.map((name) => <Checkbox key={name} label={extras[name]} name={name} defaultChecked={plan[name]} />)}
        <p className="text-sm text-muted">QuickBooks, Zapier and outbound calls are offered to businesses only once this site has them switched on.</p>
      </fieldset>
      <Field label="Most Claude may cost a day, in US dollars" name="limit" inputMode="decimal" defaultValue={dollars(plan.daily_ai_limit_micros / 10_000)}
        hint="A safety limit for each business. The assistant stops when it is reached." />
      <Field label="Reason for the change" name="reason" minLength={5} maxLength={200} />
      <p className="text-sm text-muted">Takes effect at once{on > 0 ? `, for the ${number(on)} ${on === 1 ? "business" : "businesses"} on this plan too` : ""}. A new price is only for new subscriptions and changes of plan: a business that already pays keeps its price.</p>
      <SaveBar pending={save.isPending} saved={false}>Save plan</SaveBar>
      <button type="button" className="mt-2 min-h-11 font-medium text-accent underline" onClick={close}>Cancel</button>
    </form>
  );
}
