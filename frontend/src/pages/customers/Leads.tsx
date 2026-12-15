import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CustomerItem, Lead } from "../../services/api";
import { formatCents as money, parsePrice } from "../../services/money";
import { OwnersOnly } from "../calls/OwnersOnly";
import { button, name, quiet, useCustomers } from "./Customers";

type Stage = Lead["stage"];
export const stages: Record<Stage, string> = { new: "New", contacted: "Contacted", quoted: "Quoted", won: "Won", lost: "Lost" };
const views = { open: "Open", won: "Won", lost: "Lost", all: "All" } as const;
type View = keyof typeof views;

/** A typed dollar amount as cents; blank is no estimate. Throws with a message people can act on. */
function readValue(text: string): number | null {
  if (!text.trim()) return null;
  const cents = parsePrice(text);
  if (cents === undefined) throw new Error("Enter the estimate in dollars, such as 250 or 249.50.");
  return cents;
}

/** Everything that counts leads, refreshed after a change. */
function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["leads", "dashboard"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

export function Leads() {
  return <OwnersOnly title="Leads"><LeadBoard /></OwnersOnly>;
}

function LeadBoard() {
  const { api, key } = useBusiness();
  const [view, setView] = useState<View>("open");
  const [adding, setAdding] = useState(false);
  const leads = useQuery({
    queryKey: [...key, "leads", view],
    queryFn: () => api.get<Lead[]>(`/leads${view === "all" ? "" : `?stage=${view}`}`),
  });
  return (
    <div className="space-y-6">
      <p className="text-muted">Work a customer might give you. A caller who asks for a booking or a quote becomes a lead by themselves. Estimates are yours to enter, and are never counted as revenue.</p>
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Show" className="flex flex-wrap gap-2">
          {(Object.keys(views) as View[]).map((v) => (
            <button key={v} type="button" aria-pressed={view === v} onClick={() => setView(v)}
              className={`min-h-11 rounded-md border px-4 text-sm font-medium ${view === v ? "border-accent text-accent" : "border-line"}`}>
              {views[v]}
            </button>
          ))}
        </div>
        <span className="flex-1" />
        {!adding && <button type="button" className={button} onClick={() => setAdding(true)}>Add a lead</button>}
      </div>
      {adding && <NewLead close={() => setAdding(false)} />}
      {!leads.data ? <Loading error={leads.error} retry={leads.refetch} /> : (
        <LeadList leads={leads.data} empty={view === "open" ? "No open leads." : "None."} showCustomer />
      )}
    </div>
  );
}

export function LeadList({ leads, empty, showCustomer = false }: { leads: Lead[]; empty: string; showCustomer?: boolean }) {
  if (leads.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">{empty}</p>;
  return (
    <ul className="rounded-lg border border-line bg-surface px-5 py-1">
      {leads.map((lead) => <LeadRow key={lead.id} lead={lead} showCustomer={showCustomer} />)}
    </ul>
  );
}

function LeadRow({ lead, showCustomer }: { lead: Lead; showCustomer: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [editing, setEditing] = useState(false);
  const save = useMutation({
    mutationFn: (body: Partial<Pick<Lead, "stage" | "title" | "estimated_value_cents">>) => api.patch<Lead>(`/leads/${lead.id}`, body),
    onSuccess: () => { setEditing(false); void refresh(); },
  });
  const [problem, setProblem] = useState<Error | null>(null);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      setProblem(null);
      save.mutate({ title: String(form.get("title")), estimated_value_cents: readValue(String(form.get("value"))) });
    } catch (error) { setProblem(error as Error); }
  };
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:gap-4">
        <span className="min-w-0 flex-1">
          <span className="block break-words font-medium">{lead.title}</span>
          <span className="text-sm text-muted">
            {showCustomer && <><Link to={`/customers/${lead.customer_id}`} className="text-accent underline">{lead.customer_name ?? "Name not given"}</Link>{" · "}</>}
            {lead.estimated_value_cents === null ? "No estimate" : `Estimate ${money(lead.estimated_value_cents)}`}
            {lead.call_id && <>{" · "}<Link to={`/calls/${lead.call_id}`} className="text-accent underline">From a call</Link></>}
          </span>
        </span>
        <label className="sr-only" htmlFor={`stage-${lead.id}`}>Stage of {lead.title}</label>
        <select id={`stage-${lead.id}`} value={lead.stage} disabled={save.isPending}
          onChange={(e) => save.mutate({ stage: e.target.value as Stage })}
          className="min-h-11 rounded-md border border-line bg-canvas px-3 text-base">
          {(Object.keys(stages) as Stage[]).map((s) => <option key={s} value={s}>{stages[s]}</option>)}
        </select>
        {!editing && <button type="button" className={textButton} onClick={() => setEditing(true)}>Edit</button>}
      </div>
      {editing && (
        <form onSubmit={submit} className="mt-3 grid grid-cols-1 gap-x-4 sm:grid-cols-[1fr_10rem]">
          <Field label="What they want" name="title" maxLength={200} defaultValue={lead.title} autoComplete="off" />
          <Field label="Estimate (optional)" name="value" required={false} inputMode="decimal" autoComplete="off"
            defaultValue={lead.estimated_value_cents === null ? "" : (lead.estimated_value_cents / 100).toFixed(2)} />
          <div className="sm:col-span-2">
            <FormError error={problem ?? save.error} />
            <div className="flex gap-3">
              <button type="submit" className={quiet} disabled={save.isPending}>Save</button>
              <button type="button" className={textButton} onClick={() => setEditing(false)}>Cancel</button>
            </div>
          </div>
        </form>
      )}
      {!editing && <FormError error={save.error} />}
    </li>
  );
}

/** A new lead for a customer chosen by search, or for the one given. */
export function NewLead({ close, customer }: { close: () => void; customer?: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<CustomerItem | null>(customer ?? null);
  const found = useCustomers(q);
  const [problem, setProblem] = useState<Error | null>(null);
  const create = useMutation({
    mutationFn: (body: object) => api.post<Lead>("/leads", body),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!chosen) { setProblem(new Error("Choose the customer first.")); return; }
    const form = new FormData(event.currentTarget);
    try {
      setProblem(null);
      create.mutate({ customer_id: chosen.id, title: String(form.get("title")), estimated_value_cents: readValue(String(form.get("value"))) });
    } catch (error) { setProblem(error as Error); }
  };
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">Add a lead</h2>
      {chosen ? (
        <p className="mb-4">
          For <span className="font-medium">{name(chosen)}</span>
          {!customer && <> <button type="button" className={textButton} onClick={() => setChosen(null)}>Change</button></>}
        </p>
      ) : (
        <div className="mb-4">
          <label htmlFor="lead-customer" className="mb-1 block text-sm font-medium">Customer</label>
          <input id="lead-customer" type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200}
            placeholder="Name, phone number or email" className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
          {q.trim() && found.data && (
            found.data.length === 0 ? <p className="mt-2 text-sm text-muted">No customer matches. <Link to="/customers" className="text-accent underline">Add them first</Link>.</p> : (
              <ul className="mt-2">
                {found.data.slice(0, 8).map((c) => (
                  <li key={c.id}><button type="button" className={textButton} onClick={() => setChosen(c)}>{name(c)}</button></li>
                ))}
              </ul>
            )
          )}
        </div>
      )}
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-[1fr_10rem]">
        <Field label="What they want" name="title" maxLength={200} autoComplete="off" />
        <Field label="Estimate (optional)" name="value" required={false} inputMode="decimal" autoComplete="off" hint="Your guess, in dollars" />
      </div>
      <FormError error={problem ?? create.error} />
      <div className="flex gap-3">
        <button type="submit" disabled={create.isPending} className={button}>{create.isPending ? "One moment…" : "Add lead"}</button>
        <button type="button" onClick={close} className={quiet}>Cancel</button>
      </div>
    </form>
  );
}
