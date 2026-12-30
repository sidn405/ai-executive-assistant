import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type ChangeEvent, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Checkbox, Field, FormError, Select, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness, useProfile } from "../../hooks/useBusiness";
import type { BillingDocument, CustomerItem, DocumentOptions, InvoicePayments, LineItem, Service } from "../../services/api";
import { formatMoney, parsePrice, storedPrices } from "../../services/money";
import { CallerName } from "../calls/CallerName";
import { OwnersOnly } from "../calls/OwnersOnly";
import { button, CustomerPicker, quiet } from "./Customers";

const OTHER = "other";
const date = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
const longDate = new Intl.DateTimeFormat("en-US", { month: "long", day: "numeric", year: "numeric" });
/** An issued invoice can be paid by card at any moment, so look again while one is on screen. For half an
 *  hour at most: an open page must not keep someone signed in for ever. */
const LOOK_EVERY = 5000;
const LOOKS = 360;
const maybePaid = (d: BillingDocument) => d.kind === "invoice" && d.status === "issued";

const sentAt = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
/** Dates without a time, read as that calendar day wherever the computer is. */
const day = (value: string) => new Date(`${value}T12:00:00`);

const kindLabel = { quote: "Quote", invoice: "Invoice" } as const;
const statusLabel: Record<BillingDocument["status"], string> = {
  draft: "Draft", issued: "Issued", accepted: "Accepted", declined: "Declined", paid: "Marked paid", void: "Void",
};

const statusOf = (d: Pick<BillingDocument, "status" | "paid_online">) => d.paid_online ? "Paid by card" : statusLabel[d.status];
export const title = (d: Pick<BillingDocument, "kind" | "number">) => d.number ? `${kindLabel[d.kind]} ${d.number}` : `Draft ${d.kind}`;
const percent = (basisPoints: number) => `${basisPoints / 100}%`;
const priceText = (cents: number) => (cents / 100).toFixed(2);

/** Lists, the PDF links and the home page figures all change together. */
function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["documents", "dashboard"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

export function Quotes() {
  return <OwnersOnly title="Quotes and Invoices"><Register /></OwnersOnly>;
}

function Register() {
  const { api, key } = useBusiness();
  const [kind, setKind] = useState<"" | BillingDocument["kind"]>("");
  const [adding, setAdding] = useState<BillingDocument["kind"] | null>(null);
  const documents = useQuery({
    queryKey: [...key, "documents", kind],
    queryFn: () => api.get<BillingDocument[]>(kind ? `/documents?kind=${kind}` : "/documents"),
    refetchInterval: ({ state }) => state.data?.some(maybePaid) && state.dataUpdateCount < LOOKS ? LOOK_EVERY : false,
  });
  const toCheck = (documents.data ?? []).filter((d) => d.source !== "manual" && d.status === "draft");
  return (
    <div className="space-y-8">
      <p className="text-muted">
        Prices come from your services. A price you change or type yourself is marked, and you confirm it before the document is issued.
        Nothing is sent until you send it. Customers can pay invoices by card once you turn on{" "}
        <Link to="/settings/payments" className="text-accent underline">online payments</Link>.
      </p>
      {toCheck.length > 0 && (
        <section aria-labelledby="to-check">
          <h2 id="to-check" className="mb-2 font-medium">Prepared for you to check</h2>
          <DocumentList documents={toCheck} empty="" />
        </section>
      )}
      <section aria-labelledby="all-documents">
        <div className="mb-2 flex flex-wrap items-end justify-between gap-4">
          <h2 id="all-documents" className="font-medium">All quotes and invoices</h2>
          {!adding && (
            <span className="flex gap-3">
              <button type="button" className={button} onClick={() => setAdding("quote")}>New quote</button>
              <button type="button" className={quiet} onClick={() => setAdding("invoice")}>New invoice</button>
            </span>
          )}
        </div>
        {adding && <div className="mb-4"><NewDocument kind={adding} close={() => setAdding(null)} /></div>}
        <div className="max-w-xs">
          <Select label="Show" name="kind" value={kind} onChange={(e) => setKind(e.target.value as typeof kind)}
            options={[{ value: "", label: "Quotes and invoices" }, { value: "quote", label: "Quotes" }, { value: "invoice", label: "Invoices" }]} />
        </div>
        {!documents.data ? <Loading error={documents.error} retry={documents.refetch} />
          : <DocumentList documents={documents.data} empty="None yet." />}
      </section>
      <Options />
    </div>
  );
}

export function DocumentList({ documents, empty, showCustomer = true }: { documents: BillingDocument[]; empty: string; showCustomer?: boolean }) {
  if (documents.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">{empty}</p>;
  return (
    <ul className="rounded-lg border border-line bg-surface px-5 py-1">
      {documents.map((d) => (
        <li key={d.id} className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-b border-line py-3 last:border-0">
          <Link to={`/quotes/${d.id}`} className="w-40 shrink-0 font-medium text-accent underline">{title(d)}</Link>
          <span className="min-w-0 flex-1 break-words">{showCustomer ? (d.customer_name ?? "Customer") : null}</span>
          <span className="text-sm text-muted">{statusOf(d)}{d.source === "assistant" ? ", by the assistant" : d.source === "automation" ? ", by an automation" : ""}</span>
          <span className="text-sm text-muted tabular-nums">{date.format(d.issued_on ? day(d.issued_on) : new Date(d.created_at))}</span>
          <span className="w-28 text-right font-medium tabular-nums">{formatMoney(d.total_cents, d.currency)}</span>
        </li>
      ))}
    </ul>
  );
}

interface Row { key: number; serviceId: string; description: string; quantity: string; price: string }

let nextKey = 0;
const blankRow = (): Row => ({ key: nextKey++, serviceId: OTHER, description: "", quantity: "1", price: "" });
const fromLine = (line: LineItem): Row => ({
  key: nextKey++, serviceId: line.service_id ?? OTHER, description: line.description, quantity: String(Number(line.quantity)), price: priceText(line.unit_price_cents),
});

/** A draft: new, or one being changed. */
export function NewDocument({ kind, close, customer, editing }: {
  kind: BillingDocument["kind"]; close: () => void; customer?: CustomerItem; editing?: BillingDocument;
}) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const navigate = useNavigate();
  const [chosen, setChosen] = useState<CustomerItem | null>(customer ?? null);
  const [rows, setRows] = useState<Row[]>(() => editing?.lines?.map(fromLine) ?? [blankRow()]);
  const [problem, setProblem] = useState<string | null>(null);
  const services = useQuery({ queryKey: [...key, "services"], queryFn: () => api.get<Service[]>("/services") });
  const options = useQuery({ queryKey: [...key, "documents", "options"], queryFn: () => api.get<DocumentOptions>("/documents/settings") });
  const known = new Map((services.data ?? []).map((s) => [s.id, s]));
  const save = useMutation({
    mutationFn: (body: object) => editing ? api.patch<BillingDocument>(`/documents/${editing.id}`, body) : api.post<BillingDocument>("/documents", body),
    onSuccess: (saved) => { void refresh(); close(); if (!editing) void navigate(`/quotes/${saved.id}`); },
  });
  const change = (row: Row, changes: Partial<Row>) => setRows((all) => all.map((r) => r.key === row.key ? { ...r, ...changes } : r));
  const chooseService = (row: Row, serviceId: string) => {
    const service = known.get(serviceId);
    change(row, { serviceId, description: service?.name ?? "", price: service?.price_minor == null ? "" : priceText(service.price_minor) });
  };
  const isException = (row: Row) => {
    const cents = parsePrice(row.price);
    return row.serviceId === OTHER || cents === undefined || !storedPrices(known.get(row.serviceId)).includes(cents);
  };
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const lines = [];
    for (const row of rows) {
      const cents = parsePrice(row.price);
      if (cents === undefined) { setProblem(`Give a price like 120 or 120.50 for “${row.description || "each line"}”.`); return; }
      lines.push({
        ...(row.serviceId !== OTHER && { service_id: row.serviceId }),
        description: row.description || null,
        quantity: row.quantity,
        unit_price_cents: cents,
      });
    }
    const rate = parsePrice(String(form.get("tax_rate")));
    if (rate === undefined || rate > 10000) { setProblem("Give a tax rate between 0 and 100, like 8.25."); return; }
    if (!chosen && !editing) { setProblem("Choose the customer."); return; }
    setProblem(null);
    save.mutate({
      ...(!editing && { kind }),
      ...(chosen && { customer_id: chosen.id }),
      lines, notes: String(form.get("notes")), tax_rate_bp: rate,
    });
  };
  const priced = (services.data ?? []).filter((s) => s.active);
  const rate = editing?.tax_rate_bp ?? options.data?.tax_rate_bp;
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">{editing ? `Change the ${kind}` : `New ${kind}`}</h2>
      {!customer && (editing ? <>
        {!chosen && <p className="mb-2">For <span className="font-medium">{editing.customer_name ?? "Customer"}</span></p>}
        <CustomerPicker chosen={chosen} choose={setChosen} label="Another customer (optional)" />
      </> : <CustomerPicker chosen={chosen} choose={setChosen} label="Customer" />)}
      <fieldset className="mb-4">
        <legend className="mb-2 text-sm font-medium">Lines</legend>
        <ol className="space-y-4">
          {rows.map((row, index) => (
            <li key={row.key} className="rounded-md border border-line p-3">
              <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
                <Select label={`Line ${index + 1}`} name={`service-${row.key}`} value={row.serviceId} onChange={(e) => chooseService(row, e.target.value)}
                  options={[...priced.map((s) => ({ value: s.id, label: s.name })), { value: OTHER, label: "Something else" }]} />
                <Field label="Description" name={`description-${row.key}`} maxLength={300} value={row.description} autoComplete="off"
                  required={row.serviceId === OTHER} onChange={(e) => change(row, { description: e.target.value })} />
                <Field label="Quantity" name={`quantity-${row.key}`} type="number" min={0.01} max={99999} step={0.01} value={row.quantity}
                  onChange={(e) => change(row, { quantity: e.target.value })} />
                <Field label="Unit price" name={`price-${row.key}`} inputMode="decimal" value={row.price} autoComplete="off"
                  onChange={(e) => change(row, { price: e.target.value })}
                  hint={isException(row) ? "Not your stored price: you’ll confirm it before issuing" : "Your stored price"} />
              </div>
              {rows.length > 1 && <button type="button" className={textButton} onClick={() => setRows((all) => all.filter((r) => r.key !== row.key))}>Remove line</button>}
            </li>
          ))}
        </ol>
        {rows.length < 50 && <button type="button" className={textButton} onClick={() => setRows((all) => [...all, blankRow()])}>Add a line</button>}
      </fieldset>
      {rate !== undefined && <Field label="Tax rate (%)" name="tax_rate" inputMode="decimal" defaultValue={String(rate / 100)} hint="From your settings. Change it for this one only" />}
      <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={editing?.notes ?? ""} hint="Printed on the document" />
      {problem && <p role="alert" className="mb-4 text-sm text-bad">{problem}</p>}
      <FormError error={save.error} />
      <div className="flex gap-3">
        <button type="submit" disabled={save.isPending || rate === undefined} className={button}>{save.isPending ? "One moment…" : editing ? "Save draft" : `Save draft ${kind}`}</button>
        <button type="button" onClick={close} className={quiet}>Cancel</button>
      </div>
    </form>
  );
}

export function DocumentPage() {
  return <OwnersOnly title="Quotes and Invoices"><Document /></OwnersOnly>;
}

function Document() {
  const { id = "" } = useParams();
  const { api, key, business } = useBusiness();
  const refresh = useRefresh();
  const navigate = useNavigate();
  const [editing, setEditing] = useState(false);
  const [checked, setChecked] = useState(false);
  const found = useQuery({
    queryKey: [...key, "documents", id],
    queryFn: () => api.get<BillingDocument>(`/documents/${id}`),
    // While an email waits for the worker, look again until it shows as sent.
    refetchInterval: ({ state }) => {
      if (state.data?.sends?.some((s) => s.status === "queued")) return 3000;
      return state.data && maybePaid(state.data) && state.dataUpdateCount < LOOKS ? LOOK_EVERY : false;
    },
  });
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: object }) => api.post<BillingDocument>(`/documents/${id}/${path}`, body ?? {}),
    onSuccess: (result, { path }) => { void refresh(); if (path === "invoice") void navigate(`/quotes/${result.id}`); },
  });
  const remove = useMutation({
    mutationFn: () => api.delete(`/documents/${id}`),
    onSuccess: () => { void refresh(); void navigate("/quotes"); },
  });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const d = found.data;
  const lines = d.lines ?? [];
  const exceptions = lines.filter((l) => l.price_exception).length;
  const pdf = `/api/v1/documents/${d.id}/pdf?business=${business.id}`;
  const closing = (outcome: string, question: string) => () => { if (window.confirm(question)) act.mutate({ path: "close", body: { outcome } }); };
  return (
    <div className="space-y-8">
      <p><Link to="/quotes" className="text-accent underline">All quotes and invoices</Link></p>
      {d.caller_said && d.call_id && (
        <CallerName callId={d.call_id} customerName={d.customer_name} callerName={d.caller_said} invalidate={[[...key, "documents", id]]} />
      )}
      <section aria-labelledby="document" className="rounded-lg border border-line bg-surface p-5">
        <div className="mb-4 flex flex-wrap items-baseline justify-between gap-4">
          <h2 id="document" className="text-xl font-semibold">{title(d)}</h2>
          <span className="flex gap-4">
            <a href={pdf} target="_blank" rel="noreferrer" className="font-medium text-accent underline">Preview PDF</a>
            <a href={`${pdf}&download=true`} className="font-medium text-accent underline">Download</a>
          </span>
        </div>
        <dl className="mb-4 grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-[auto_1fr]">
          <dt className="text-muted">Customer</dt>
          <dd><Link to={`/customers/${d.customer_id}`} className="text-accent underline">{d.customer_name ?? "Customer"}</Link></dd>
          <dt className="text-muted">Status</dt>
          <dd>
            {statusOf(d)}
            {d.source === "assistant" && (d.call_id
              ? <> (drafted by the assistant on <Link to={`/calls/${d.call_id}`} className="text-accent underline">a call</Link>)</>
              : " (drafted by the assistant on a call)")}
            {d.source === "automation" && " (prepared by an automation)"}
          </dd>
          {d.issued_on && <><dt className="text-muted">Issued</dt><dd>{longDate.format(day(d.issued_on))}</dd></>}
          {d.valid_until && <><dt className="text-muted">Valid until</dt><dd>{longDate.format(day(d.valid_until))}</dd></>}
          {d.due_on && <><dt className="text-muted">Due</dt><dd>{longDate.format(day(d.due_on))}</dd></>}
          {d.paid_on && <><dt className="text-muted">{d.paid_online ? "Paid" : "Marked paid"}</dt><dd>{longDate.format(day(d.paid_on))}</dd></>}
          {d.quote_id && <><dt className="text-muted">From</dt><dd><Link to={`/quotes/${d.quote_id}`} className="text-accent underline">the quote</Link></dd></>}
        </dl>
        {editing ? <NewDocument kind={d.kind} editing={d} close={() => setEditing(false)} /> : (
          <>
            <table className="w-full text-left">
              <thead><tr className="border-b border-line text-sm text-muted">
                <th className="py-2 font-medium">Description</th><th className="py-2 text-right font-medium">Qty</th>
                <th className="py-2 text-right font-medium">Unit price</th><th className="py-2 text-right font-medium">Amount</th>
              </tr></thead>
              <tbody>
                {lines.map((line) => (
                  <tr key={line.position} className="border-b border-line align-top">
                    <td className="py-2 pr-2 break-words">
                      {line.description}
                      {line.price_exception && <span className="block text-sm text-warn">Not your stored price</span>}
                    </td>
                    <td className="py-2 text-right tabular-nums">{Number(line.quantity)}</td>
                    <td className="py-2 text-right tabular-nums">{formatMoney(line.unit_price_cents, d.currency)}</td>
                    <td className="py-2 text-right tabular-nums">{formatMoney(line.line_total_cents, d.currency)}</td>
                  </tr>
                ))}
              </tbody>
              <tfoot className="tabular-nums">
                <tr><td colSpan={3} className="pt-3 text-right">Subtotal</td><td className="pt-3 text-right">{formatMoney(d.subtotal_cents, d.currency)}</td></tr>
                <tr><td colSpan={3} className="text-right">{d.tax_label} ({percent(d.tax_rate_bp)})</td><td className="text-right">{formatMoney(d.tax_cents, d.currency)}</td></tr>
                <tr className="font-semibold"><td colSpan={3} className="text-right">Total</td><td className="text-right">{formatMoney(d.total_cents, d.currency)}</td></tr>
              </tfoot>
            </table>
            {d.notes && <p className="mt-4 whitespace-pre-wrap break-words">{d.notes}</p>}
          </>
        )}
      </section>
      {d.status === "draft" && !editing && (
        <section aria-labelledby="issue" className="rounded-lg border border-line bg-surface p-5">
          <h2 id="issue" className="mb-2 font-medium">Issue it</h2>
          <p className="mb-4 text-muted">Issuing gives it the next number and today’s date. After that it can’t be changed, only sent and marked. Nothing is sent yet.</p>
          {exceptions > 0 && (
            <Checkbox label={exceptions === 1 ? "I’ve checked the price that isn’t my stored price" : `I’ve checked the ${exceptions} prices that aren’t my stored prices`}
              checked={checked} onChange={(e: ChangeEvent<HTMLInputElement>) => setChecked(e.target.checked)} />
          )}
          <FormError error={act.error ?? remove.error} />
          <div className="flex flex-wrap gap-3">
            <button type="button" className={button} disabled={act.isPending || (exceptions > 0 && !checked)}
              onClick={() => act.mutate({ path: "issue", body: { confirm_exceptions: exceptions > 0 && checked } })}>Issue {d.kind}</button>
            <button type="button" className={quiet} onClick={() => setEditing(true)}>Change</button>
            <span className="flex-1" />
            <button type="button" className={textButton} disabled={remove.isPending}
              onClick={() => { if (window.confirm(`Delete this draft ${d.kind}?`)) remove.mutate(); }}>Delete draft</button>
          </div>
        </section>
      )}
      {d.status !== "draft" && (
        <section aria-labelledby="outcome" className="rounded-lg border border-line bg-surface p-5">
          <h2 id="outcome" className="mb-2 font-medium">What happened</h2>
          <FormError error={act.error} />
          <div className="flex flex-wrap gap-3">
            {d.kind === "quote" && d.status === "issued" && <>
              <button type="button" className={quiet} disabled={act.isPending} onClick={closing("accepted", "Mark this quote accepted?")}>Accepted</button>
              <button type="button" className={quiet} disabled={act.isPending} onClick={closing("declined", "Mark this quote declined?")}>Declined</button>
            </>}
            {d.kind === "quote" && (d.status === "issued" || d.status === "accepted") && (
              <button type="button" className={quiet} disabled={act.isPending} onClick={() => act.mutate({ path: "invoice" })}>Make an invoice from it</button>
            )}
            {d.kind === "invoice" && d.status === "issued" && <>
              <button type="button" className={quiet} disabled={act.isPending}
                onClick={closing("paid", "Record that this invoice was paid some other way? No payment is taken, and its payment link stops working.")}>Mark paid</button>
              <button type="button" className={quiet} disabled={act.isPending}
                onClick={closing("void", "Void this invoice? It keeps its number, and can’t be sent or paid after this.")}>Void</button>
            </>}
            {d.status !== "issued" && <p className="text-muted">{statusOf(d)}.</p>}
          </div>
        </section>
      )}
      {d.kind === "invoice" && d.status !== "draft" && <CardPayments document={d} />}
      {d.status !== "draft" && d.status !== "void" && d.status !== "declined" && <Send document={d} />}
    </div>
  );
}

function disputeText({ dispute, answer_by }: InvoicePayments["payments"][number]) {
  const by = answer_by ? `by ${longDate.format(new Date(answer_by))}` : "soon";
  switch (dispute) {
    case "asked": return answer_by
      ? `The customer’s bank is asking about this payment. No money was taken back. Answer ${by} in your Stripe dashboard.`
      : "The customer’s bank asked about this payment. No money was taken back.";
    case "open": return `The customer is disputing this payment, and their bank has taken the money back for now. Answer ${by} in your Stripe dashboard, or the money is lost.`;
    case "waiting": return "The customer is disputing this payment. Their bank has your answer and is deciding.";
    case "lost": return "The customer’s bank decided for the customer, so the disputed money isn’t coming back.";
    case "won": return "The customer disputed this payment, and their bank decided in your favor.";
  }
}

function CardPayments({ document: d }: { document: BillingDocument }) {
  const { api, key } = useBusiness();
  const [copied, setCopied] = useState(false);
  const found = useQuery({
    queryKey: [...key, "documents", d.id, "payments", d.status],
    queryFn: () => api.get<InvoicePayments>(`/documents/${d.id}/payments`),
  });
  if (!found.data) return found.error ? <Loading error={found.error} retry={found.refetch} /> : null;
  const { pay_url, payments } = found.data;
  if (d.status !== "issued" && payments.length === 0) return null;
  return (
    <section aria-labelledby="card-payments" className="rounded-lg border border-line bg-surface p-5">
      <h2 id="card-payments" className="mb-2 font-medium">Card payments</h2>
      {payments.map((p) => (
        <div key={p.paid_at} className="mb-2">
          <p>
            {formatMoney(p.amount_cents, p.currency)} paid by card, {sentAt.format(new Date(p.paid_at))}
            {p.mode !== "live" && <span className="text-muted"> (test payment, no real money)</span>}
          </p>
          <p className="text-sm text-muted">{formatMoney(p.fee_cents, p.currency)} site fee, plus Stripe’s own fee</p>
          {p.refunded_cents > 0 && <p className="text-sm">{formatMoney(p.refunded_cents, p.currency)} refunded. The site fee isn’t returned with a refund.</p>}
          {p.dispute && <p className={`text-sm ${p.dispute === "won" ? "" : p.dispute === "asked" ? "text-warn" : "text-bad"}`}>{disputeText(p)}</p>}
          {p.unexpected && <p className="text-sm text-warn">This arrived after the invoice was already closed. You may need to refund it in your Stripe dashboard.</p>}
        </div>
      ))}
      {d.status === "issued" && (pay_url ? (
        <>
          <p className="mb-3 text-muted">Emails of this invoice include its payment link. You can also copy the link and send it yourself. Anyone who has it can see the amount and pay.</p>
          <button type="button" className={quiet} onClick={() => { void navigator.clipboard.writeText(pay_url).then(() => setCopied(true)); }}>Copy payment link</button>
          <span role="status" className="ml-3 text-sm text-muted">{copied && "Copied"}</span>
        </>
      ) : (
        <p className="text-muted">This invoice can’t be paid by card yet. See <Link to="/settings/payments" className="text-accent underline">online payments</Link>.</p>
      ))}
    </section>
  );
}

function Send({ document: d }: { document: BillingDocument }) {
  const { api, business } = useBusiness();
  const refresh = useRefresh();
  const { profile } = useProfile();
  const send = useMutation({
    mutationFn: (body: object) => api.post<BillingDocument>(`/documents/${d.id}/send`, body),
    onSuccess: () => { void refresh(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    send.mutate({ to: String(form.get("to")), message: String(form.get("message")) });
  };
  const replyTo = profile.data?.email ?? null;
  return (
    <section aria-labelledby="send" className="rounded-lg border border-line bg-surface p-5">
      <h2 id="send" className="mb-2 font-medium">Send by email</h2>
      <p className="mb-4 text-muted">
        Sending is your approval. The PDF goes from the app’s address under {business.name}’s name,
        {replyTo ? ` and replies go to ${replyTo}.` : " and replies come back to no one: add your email under Settings first."}
      </p>
      <form onSubmit={submit}>
        <Field label="To (optional)" name="to" type="email" required={false} maxLength={254} autoComplete="off" hint="The customer’s email on record if left empty" />
        <TextArea label="Your message (optional)" name="message" rows={3} hint="Above a short summary with the total" />
        <FormError error={send.error} />
        <button type="submit" className={button} disabled={send.isPending}>{send.isPending ? "One moment…" : `Send ${d.kind}`}</button>
      </form>
      {(d.sends ?? []).length > 0 && (
        <ul className="mt-4 text-sm">
          {(d.sends ?? []).map((s) => (
            <li key={s.id}>{s.status === "sent" && s.sent_at ? `Sent to ${s.to_email}, ${sentAt.format(new Date(s.sent_at))}` : `Sending to ${s.to_email}…`}</li>
          ))}
        </ul>
      )}
    </section>
  );
}

function Options() {
  const { api, key, business } = useBusiness();
  const queryClient = useQueryClient();
  const [saved, setSaved] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [logoVersion, setLogoVersion] = useState(0);
  const options = useQuery({ queryKey: [...key, "documents", "options"], queryFn: () => api.get<DocumentOptions>("/documents/settings") });
  const after = () => queryClient.invalidateQueries({ queryKey: [...key, "documents", "options"] });
  const save = useMutation({
    mutationFn: (body: object) => api.patch<DocumentOptions>("/documents/settings", body),
    onSuccess: () => { setSaved(true); void after(); },
  });
  const logo = useMutation({
    mutationFn: (data: string | null) => data === null ? api.delete("/documents/settings/logo") : api.put("/documents/settings/logo", { data }),
    onSuccess: () => { setLogoVersion((v) => v + 1); void after(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const rate = parsePrice(String(form.get("tax_rate")));
    if (rate === undefined || rate > 10000) { setProblem("Give a tax rate between 0 and 100, like 8.25."); return; }
    setProblem(null);
    setSaved(false);
    save.mutate({
      accent_color: String(form.get("accent_color")), tax_label: String(form.get("tax_label")), tax_rate_bp: rate,
      quote_valid_days: Number(form.get("quote_valid_days")), payment_terms_days: Number(form.get("payment_terms_days")),
      footer: String(form.get("footer")),
    });
  };
  const upload = (event: ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > 2_000_000) { setProblem("Use an image under 2 MB."); return; }
    setProblem(null);
    const reader = new FileReader();
    reader.onload = () => { logo.mutate(String(reader.result).split(",", 2)[1] ?? ""); };
    reader.readAsDataURL(file);
  };
  return (
    <section aria-labelledby="document-options">
      <h2 id="document-options" className="mb-2 font-medium">Branding, tax and terms</h2>
      {!options.data ? <Loading error={options.error} retry={options.refetch} /> : (
        <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
          <div className="mb-4">
            <p className="mb-1 text-sm font-medium">Logo</p>
            {options.data.has_logo
              ? <img src={`/api/v1/documents/settings/logo?business=${business.id}&v=${logoVersion}`} alt="Your logo" className="mb-2 max-h-16 max-w-48" />
              : <p className="mb-2 text-sm text-muted">None. Documents show your business name.</p>}
            <div className="flex flex-wrap items-center gap-3">
              <label className={`${quiet} inline-flex cursor-pointer items-center`}>
                {options.data.has_logo ? "Replace logo" : "Add a logo"}
                <input type="file" accept="image/png,image/jpeg" className="sr-only" onChange={upload} disabled={logo.isPending} />
              </label>
              {options.data.has_logo && <button type="button" className={textButton} disabled={logo.isPending} onClick={() => logo.mutate(null)}>Remove</button>}
              <span className="text-sm text-muted">PNG or JPEG, up to 2 MB</span>
            </div>
            <FormError error={logo.error} />
          </div>
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            <Field label="Colour" name="accent_color" type="color" defaultValue={options.data.accent_color} hint="For headings and rules" />
            <Field label="Tax name" name="tax_label" maxLength={40} defaultValue={options.data.tax_label} />
            <Field label="Tax rate (%)" name="tax_rate" inputMode="decimal" defaultValue={String(options.data.tax_rate_bp / 100)} hint="0 if you don’t charge tax" />
            <Field label="Days a quote stays valid" name="quote_valid_days" type="number" min={1} max={365} defaultValue={options.data.quote_valid_days} />
            <Field label="Days to pay an invoice" name="payment_terms_days" type="number" min={0} max={365} defaultValue={options.data.payment_terms_days} />
          </div>
          <TextArea label="Footer (optional)" name="footer" rows={2} maxLength={500} defaultValue={options.data.footer ?? ""} hint="Printed at the bottom, such as how to pay" />
          <p className="mb-4 text-sm text-muted">For documents drafted from now on. Next numbers: Q-{String(options.data.next_quote_number).padStart(4, "0")} and INV-{String(options.data.next_invoice_number).padStart(4, "0")}.</p>
          {problem && <p role="alert" className="mb-4 text-sm text-bad">{problem}</p>}
          <FormError error={save.error} />
          <div className="flex items-center gap-3">
            <button type="submit" className={quiet} disabled={save.isPending}>Save</button>
            {saved && <span role="status" className="text-sm text-muted">Saved.</span>}
          </div>
        </form>
      )}
    </section>
  );
}
