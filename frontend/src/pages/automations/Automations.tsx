import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Checkbox, Field, FormError, Select, TextArea, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Automation, AutomationInput, AutomationRun, Automations as Found, CustomerItem, Service } from "../../services/api";
import { planNames } from "../../services/planNames";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";
import { button, CustomerPicker, quiet } from "../customers/Customers";

type Trigger = Automation["trigger"];
type Work = AutomationInput["do"];
type Action = Work["action"];

const triggers: Record<Trigger, string> = {
  appointment_finished: "An appointment finishes",
  quote_unanswered: "A quote is issued and not answered",
  quote_accepted: "A quote is accepted",
  invoice_unpaid: "An invoice is not paid by its due date",
  invoice_paid: "An invoice is paid",
  customer_added: "You add a customer",
  lead_added: "A lead is added",
  lead_won: "A lead is won",
  caller_message: "A caller leaves a message",
  task_added: "A task is added",
  task_done: "A task is done",
  schedule: "On a schedule",
};
const actions: Record<Action, string> = {
  email_customer: "Email the customer",
  add_task: "Add a task",
  prepare_document: "Prepare a quote or invoice",
};
const weekdays = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
const statuses: Record<AutomationRun["status"], string> = {
  waiting: "Waiting", done: "Done", skipped: "Not needed", failed: "Didn’t work", stopped: "Stopped",
};

type Draft = AutomationInput & { customer_name?: string | null };
const starter = (name: string, trigger: Trigger, wait_hours: number, work: Work, schedule?: AutomationInput["schedule"]): Draft =>
  ({ name, enabled: true, trigger, wait_hours, do: work, schedule: schedule ?? null });
const email = (subject: string, body: string): Work => ({ action: "email_customer", subject, body, mode: "draft" });

/** A place to begin. Nothing is saved until the owner has read it and pressed the button. */
const starters: Draft[] = [
  starter("Thank a customer after a visit", "appointment_finished", 24, email(
    "Thank you from {business_name}",
    "Hello {customer_name},\n\nThank you for having us on {appointment_date}. If anything wasn’t right, reply to this email and we’ll look into it.\n\n{business_name}")),
  starter("Follow up a quote", "quote_unanswered", 72, email(
    "Your quote {number}",
    "Hello {customer_name},\n\nWe wanted to check that you received quote {number} for {total}. It is good until {valid_until}. Reply to this email with any questions.\n\n{business_name}")),
  starter("Remind about an unpaid invoice", "invoice_unpaid", 72, email(
    "Invoice {number} is past due",
    "Hello {customer_name},\n\nInvoice {number} for {total} was due on {due_date}. If you have already paid, please ignore this email.\n\n{business_name}")),
  starter("Prepare the invoice for an accepted quote", "quote_accepted", 0, { action: "prepare_document", kind: "invoice", copy_quote: true, lines: [] }),
  starter("A task every week", "schedule", 0, { action: "add_task", title: "Check the supplies", notes: null, due_in_days: 0, remind: false },
    { every: "week", at: "09:00", weekday: 0, month_day: null }),
];
const blank = starter("", "appointment_finished", 0, email("", ""));

const ordinal = (n: number) => `${n}${["th", "st", "nd", "rd"][n % 100 > 10 && n % 100 < 14 ? 0 : n % 10] ?? "th"}`;
const clock = (at: string) => at.slice(0, 5);
const waits = (hours: number) => {
  const [n, unit] = hours % 24 ? [hours, "hour"] : [hours / 24, "day"];
  return `${n} ${unit}${n === 1 ? "" : "s"}`;
};

function whenLine(a: Automation) {
  const s = a.schedule;
  if (s) {
    if (s.every === "week") return `Every ${weekdays[s.weekday ?? 0]} at ${clock(s.at)}`;
    if (s.every === "month") return `On the ${ordinal(s.month_day ?? 1)} of each month at ${clock(s.at)}`;
    return `Every day at ${clock(s.at)}`;
  }
  return a.wait_hours ? `${triggers[a.trigger]}, then ${waits(a.wait_hours)} later` : triggers[a.trigger];
}

function doLine({ do: work }: Automation) {
  if (work.action === "add_task") return `Adds the task “${work.title}”`;
  if (work.action === "email_customer") return work.mode === "send" ? "Emails the customer without asking you" : "Writes an email for you to check";
  return `Prepares a draft ${work.kind} for you to check`;
}

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: [...key, "automations"] });
}

export function Automations() {
  return <OwnersOnly title="Automations"><Board /></OwnersOnly>;
}

function Board() {
  const { api, key, business } = useBusiness();
  const [adding, setAdding] = useState<Draft | null>(null);
  const [editing, setEditing] = useState<string | null>(null);
  const found = useQuery({ queryKey: [...key, "automations"], queryFn: () => api.get<Found>("/automations") });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { included, plans, mentions, suggestions, items } = found.data;
  const owner = business.role === "owner";
  return (
    <div className="space-y-8">
      <p className="text-muted">
        When something happens, or on a schedule, a task is added, an email is written or a document is prepared for you.
        An automation applies to what happens after you add it. Quotes and invoices are always drafts for you to check.
      </p>
      {!included && (
        <p className="rounded-lg border border-warn p-4">
          Automations come with {planNames(plans)}.{items.length > 0 && " Yours are kept, but do nothing until you are on one."}{" "}
          {owner && <Link to="/billing" className="text-accent underline">See plans</Link>}
        </p>
      )}
      {!owner && <ReadOnlyNote only="Only the owner can change automations." />}
      <section aria-labelledby="yours">
        <h2 id="yours" className="mb-3 font-medium">Your automations</h2>
        {items.length === 0 ? <p className="rounded-lg border border-line bg-surface p-5 text-muted">None yet.</p> : (
          <ul className="rounded-lg border border-line bg-surface px-5 py-1">
            {items.map((a) => (
              <li key={a.id} className="border-b border-line py-3 last:border-0">
                {editing === a.id
                  ? <Editor start={a} id={a.id} mentions={mentions} close={() => setEditing(null)} />
                  : <Row automation={a} owner={owner} edit={() => { setAdding(null); setEditing(a.id); }} />}
              </li>
            ))}
          </ul>
        )}
      </section>
      {owner && included && (adding ? (
        <div className="rounded-lg border border-line bg-surface p-5">
          <Editor key={adding.name} start={adding} mentions={mentions} close={() => setAdding(null)} />
        </div>
      ) : (
        <section aria-labelledby="add">
          <h2 id="add" className="mb-3 font-medium">Add one</h2>
          <ul className="flex flex-wrap gap-2">
            {[...suggestions.map((s) => ({ ...s, enabled: true })), ...starters, blank].map((s) => (
              <li key={s.name}><button type="button" className={quiet} onClick={() => { setEditing(null); setAdding(s); }}>{s.name || "Start from nothing"}</button></li>
            ))}
          </ul>
        </section>
      ))}
      <History />
    </div>
  );
}

/** What the server needs to save one again, without what it works out itself. */
const inputOf = (a: Automation): AutomationInput => ({
  name: a.name, enabled: a.enabled, trigger: a.trigger, wait_hours: a.wait_hours, schedule: a.schedule, customer_id: a.customer_id, do: a.do,
});

function Row({ automation: a, owner, edit }: { automation: Automation; owner: boolean; edit: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const save = useMutation({
    mutationFn: (enabled: boolean) => api.put<Automation>(`/automations/${a.id}`, { ...inputOf(a), enabled }),
    onSuccess: () => { void refresh(); },
  });
  return (
    <>
      <div className="flex flex-wrap items-start justify-between gap-x-4">
        <div className="min-w-0 flex-1 basis-64">
          <p className="font-medium break-words">{a.name}</p>
          <p className="text-sm break-words text-muted">
            {!a.enabled && <span className="font-medium text-warn">Off · </span>}
            {whenLine(a)}. {doLine(a)}{a.customer_name ? ` for ${a.customer_name}` : ""}.
          </p>
          {a.next_run_at && <p className="text-sm text-muted">Next: <time dateTime={a.next_run_at}>{when.format(new Date(a.next_run_at))}</time></p>}
        </div>
        {owner && (
          <div className="flex gap-4">
            <button type="button" className={textButton} disabled={save.isPending} onClick={() => save.mutate(!a.enabled)}
              aria-label={`Turn ${a.enabled ? "off" : "on"} ${a.name}`}>Turn {a.enabled ? "off" : "on"}</button>
            <button type="button" className={textButton} onClick={edit} aria-label={`Edit ${a.name}`}>Edit</button>
          </div>
        )}
      </div>
      <FormError error={save.error} />
    </>
  );
}

interface Line { key: number; service_id: string; quantity: string }
let lineKey = 0;

function Editor({ start, id, mentions, close }: { start: Draft; id?: string; mentions: Found["mentions"]; close: () => void }) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const [trigger, setTrigger] = useState<Trigger>(start.trigger);
  const [action, setAction] = useState<Action>(start.do.action);
  const [every, setEvery] = useState(start.schedule?.every ?? "week");
  const [customer, setCustomer] = useState<CustomerItem | null>(null);
  const [copies, setCopies] = useState(start.do.action === "prepare_document" && start.do.copy_quote);
  const [kind, setKind] = useState(start.do.action === "prepare_document" ? start.do.kind : "invoice");
  const [lines, setLines] = useState<Line[]>(() => (start.do.action === "prepare_document" ? start.do.lines ?? [] : [])
    .map((l) => ({ key: ++lineKey, service_id: l.service_id, quantity: String(Number(l.quantity)) })));
  const [problem, setProblem] = useState<Error | null>(null);
  const services = useQuery({ queryKey: [...key, "services"], queryFn: () => api.get<Service[]>("/services"), enabled: action === "prepare_document" });
  const finish = () => { void refresh(); close(); };
  const save = useMutation({
    mutationFn: (body: AutomationInput) => id ? api.put<Automation>(`/automations/${id}`, body) : api.post<Automation>("/automations", body),
    onSuccess: finish,
  });
  const remove = useMutation({ mutationFn: () => api.delete(`/automations/${id}`), onSuccess: finish });

  const scheduled = trigger === "schedule";
  const inDays = trigger === "invoice_unpaid" || start.wait_hours % 24 === 0;
  const task = start.do.action === "add_task" ? start.do : null;
  const message = start.do.action === "email_customer" ? start.do : null;
  const copying = copies && trigger === "quote_accepted" && kind === "invoice";
  // Only a service with one stored price can be filled in with nobody looking.
  const priced = (services.data ?? []).filter((s) => s.active && s.price_minor !== null && !["per_unit", "tiered", "quote_only"].includes(s.price_type));
  const words = (mentions[trigger] ?? []).map((m) => `{${m}}`).join(", ");

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const text = (field: string) => String(form.get(field) ?? "").trim();
    const customerId = customer?.id ?? start.customer_id ?? null;
    if (scheduled && action !== "add_task" && !customerId) { setProblem(new Error("Choose the customer it is for.")); return; }
    if (action === "prepare_document" && !copying && lines.length === 0) { setProblem(new Error("Add at least one service.")); return; }
    setProblem(null);
    const work: Work = action === "add_task"
      ? { action, title: text("title"), notes: text("notes") || null, due_in_days: text("due_in_days") ? Number(text("due_in_days")) : null, remind: form.has("remind") }
      : action === "email_customer"
        ? { action, subject: text("subject"), body: text("body"), mode: form.has("send") ? "send" : "draft" }
        : { action, kind, copy_quote: copying, notes: copying ? null : text("notes") || null,
            lines: copying ? [] : lines.map((l) => ({ service_id: l.service_id, quantity: l.quantity })) };
    save.mutate({
      name: text("name"), enabled: start.enabled, trigger, do: work,
      wait_hours: scheduled ? 0 : Number(text("wait")) * (text("unit") === "hours" ? 1 : 24),
      schedule: scheduled ? {
        every, at: clock(text("at")),
        weekday: every === "week" ? Number(text("weekday")) : null,
        month_day: every === "month" ? Number(text("month_day")) : null,
      } : null,
      customer_id: scheduled ? customerId : null,
    });
  }

  return (
    <form onSubmit={submit} aria-label={id ? `Edit ${start.name}` : "New automation"}>
      <Field label="Name" name="name" maxLength={200} defaultValue={start.name} autoComplete="off" />
      {id ? <p className="mb-4"><span className="text-sm font-medium">When: </span>{triggers[trigger]}</p> : (
        <Select label="When" name="trigger" value={trigger} onChange={(e) => setTrigger(e.target.value as Trigger)}
          options={Object.entries(triggers).map(([value, label]) => ({ value, label }))} />
      )}
      {scheduled ? (
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-3">
          <Select label="How often" name="every" value={every} onChange={(e) => setEvery(e.target.value as typeof every)}
            options={[{ value: "day", label: "Every day" }, { value: "week", label: "Every week" }, { value: "month", label: "Every month" }]} />
          {every === "week" && <Select label="On" name="weekday" defaultValue={String(start.schedule?.weekday ?? 0)}
            options={weekdays.map((label, i) => ({ value: String(i), label }))} />}
          {every === "month" && <Field label="Day of the month" name="month_day" type="number" min={1} max={31} defaultValue={start.schedule?.month_day ?? 1}
            hint="The last day, in a shorter month" />}
          <Field label="At" name="at" type="time" defaultValue={clock(start.schedule?.at ?? "09:00")} hint="In your business’s time zone" />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <Field label={trigger === "invoice_unpaid" ? "Days after the due date" : "Wait"} name="wait" type="number" min={0} max={trigger === "invoice_unpaid" ? 90 : 2160} step={1}
            defaultValue={inDays ? start.wait_hours / 24 : start.wait_hours} hint={trigger === "invoice_unpaid" ? undefined : "0 for right away. At most 90 days"} />
          {trigger !== "invoice_unpaid" && <Select label="Counted in" name="unit" defaultValue={inDays ? "days" : "hours"}
            options={[{ value: "days", label: "Days" }, { value: "hours", label: "Hours" }]} />}
        </div>
      )}
      <Select label="Do this" name="action" value={action} onChange={(e) => setAction(e.target.value as Action)}
        options={Object.entries(actions).map(([value, label]) => ({ value, label }))} />
      {scheduled && <>
        {!customer && start.customer_id && <p className="mb-2">For <span className="font-medium">{start.customer_name ?? "Customer"}</span></p>}
        <CustomerPicker chosen={customer} choose={setCustomer}
          label={start.customer_id ? "Another customer (optional)" : action === "add_task" ? "Customer (optional)" : "Customer"} />
      </>}

      {action === "add_task" && <>
        <Field label="Task" name="title" maxLength={200} defaultValue={task?.title} autoComplete="off" />
        <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={task?.notes ?? ""} />
        <Field label="Due in how many days (optional)" name="due_in_days" type="number" min={0} max={365} required={false} defaultValue={task?.due_in_days ?? ""} hint="0 for the same day" />
        <Checkbox label="Email me a reminder on the morning it is due" name="remind" defaultChecked={task?.remind} />
      </>}
      {action === "email_customer" && <>
        <Field label="Subject" name="subject" maxLength={200} defaultValue={message?.subject} autoComplete="off" />
        <TextArea label="Message" name="body" rows={7} maxLength={10000} required defaultValue={message?.body} />
        <Checkbox label="Send it without asking me" name="send" defaultChecked={message?.mode === "send"} />
        <p className="mb-4 text-sm text-muted">
          Otherwise it waits on the <Link to="/email" className="text-accent underline">Email page</Link> for you to check.
          At most 20 automatic emails go out in an hour; the rest wait for you.
        </p>
      </>}
      {action !== "prepare_document" && <p className="mb-4 text-sm break-words text-muted">Filled in for you: {words}</p>}
      {action === "prepare_document" && <>
        <Select label="Which document" name="kind" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}
          options={[{ value: "invoice", label: "Invoice" }, { value: "quote", label: "Quote" }]} />
        {trigger === "quote_accepted" && kind === "invoice" && (
          <Checkbox label="Copy the accepted quote" checked={copies} onChange={(e) => setCopies(e.target.checked)} />
        )}
        {!copying && (!services.data ? <Loading error={services.error} retry={services.refetch} /> : (
          <fieldset className="mb-4">
            <legend className="mb-2 text-sm font-medium">Services, at your stored prices on the day</legend>
            {priced.length === 0 && <p className="text-muted">None of your services has a single stored price. Add one in the Knowledge Base first.</p>}
            {lines.map((line, index) => (
              <div key={line.key} className="grid grid-cols-1 items-start gap-x-4 sm:grid-cols-[1fr_8rem_auto]">
                <Select label={`Service ${index + 1}`} name={`service-${line.key}`} value={line.service_id}
                  onChange={(e) => setLines((all) => all.map((l) => l.key === line.key ? { ...l, service_id: e.target.value } : l))}
                  options={[...(priced.some((s) => s.id === line.service_id) ? [] : [{ value: line.service_id, label: "No longer available" }]), ...priced.map((s) => ({ value: s.id, label: s.name }))]} />
                <Field label={`Quantity ${index + 1}`} name={`quantity-${line.key}`} type="number" min={0.01} max={99999} step={0.01} value={line.quantity}
                  onChange={(e) => setLines((all) => all.map((l) => l.key === line.key ? { ...l, quantity: e.target.value } : l))} />
                <button type="button" className={`${textButton} mb-4 justify-self-start sm:mt-6`} onClick={() => setLines((all) => all.filter((l) => l.key !== line.key))}
                  aria-label={`Remove service ${index + 1}`}>Remove</button>
              </div>
            ))}
            {priced[0] && lines.length < 50 && (
              <button type="button" className={textButton} onClick={() => setLines((all) => [...all, { key: ++lineKey, service_id: priced[0]?.id ?? "", quantity: "1" }])}>Add a service</button>
            )}
          </fieldset>
        ))}
        {!copying && <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={start.do.action === "prepare_document" ? start.do.notes ?? "" : ""} hint="Printed on the document" />}
        <p className="mb-4 text-sm text-muted">It waits as a draft in <Link to="/quotes" className="text-accent underline">Quotes and Invoices</Link>. You issue and send it.</p>
      </>}

      <FormError error={problem ?? save.error ?? remove.error} />
      <div className="flex flex-wrap items-center gap-3">
        <button type="submit" className={button} disabled={save.isPending}>{save.isPending ? "One moment…" : id ? "Save changes" : "Add automation"}</button>
        <button type="button" className={quiet} onClick={close}>Cancel</button>
        {id && <button type="button" disabled={remove.isPending} className="min-h-11 font-medium text-bad underline disabled:opacity-60"
          onClick={() => { if (window.confirm(`Delete “${start.name}” and its history? What it made stays.`)) remove.mutate(); }}>Delete</button>}
      </div>
    </form>
  );
}

const madeAt = (run: AutomationRun) => ({
  add_task: { to: "/tasks", label: "Tasks" },
  email_customer: { to: "/email", label: "Email" },
  prepare_document: { to: `/quotes/${run.made_id}`, label: "Open the draft" },
})[run.action];

function History() {
  const { api, key } = useBusiness();
  const runs = useQuery({ queryKey: [...key, "automations", "runs"], queryFn: () => api.get<AutomationRun[]>("/automations/runs"),
    // Looks again while one is due, so that what it did appears by itself.
    refetchInterval: ({ state }) => state.data?.some((r) => r.status === "waiting" && new Date(r.due_at).getTime() < Date.now() + 60_000) ? 5000 : false,
  });
  return (
    <section aria-labelledby="history">
      <h2 id="history" className="mb-3 font-medium">What they did</h2>
      {!runs.data ? <Loading error={runs.error} retry={runs.refetch} /> : runs.data.length === 0 ? (
        <p className="rounded-lg border border-line bg-surface p-5 text-muted">Nothing yet.</p>
      ) : (
        <ul className="rounded-lg border border-line bg-surface px-5 py-1">
          {runs.data.map((r) => {
            const at = r.status === "waiting" ? r.due_at : r.finished_at ?? r.due_at;
            return (
              <li key={r.id} className="border-b border-line py-3 last:border-0">
                <p className="flex flex-wrap gap-x-3">
                  <span className="font-medium break-words">{r.name}</span>
                  {r.customer_id && <Link to={`/customers/${r.customer_id}`} className="text-accent underline">{r.customer_name ?? "Customer"}</Link>}
                </p>
                <p className="flex flex-wrap gap-x-3 text-sm text-muted">
                  <span className={r.status === "failed" || r.status === "stopped" ? "font-medium text-bad" : ""}>{statuses[r.status]}{r.status === "waiting" ? " until" : ""}</span>
                  <time dateTime={at}>{when.format(new Date(at))}</time>
                  {r.made_id && <Link to={madeAt(r).to} className="text-accent underline">{madeAt(r).label}</Link>}
                </p>
                {r.note && <p className="text-sm">{r.note}</p>}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
