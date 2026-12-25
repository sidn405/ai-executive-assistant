import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useParams } from "react-router";
import { Field, FormError, SaveBar, Select, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Appointment, BillingDocument, CallItem, CustomerItem, CustomerNote, Lead, Task } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { CallList, when } from "../calls/parts";
import { button, contacts, name, quiet, useCustomers } from "./Customers";
import { LeadList, NewLead } from "./Leads";
import { NewTask, TaskList } from "./Tasks";
import { AppointmentList, NewAppointment } from "./Calendar";
import { CustomerNewsletters } from "../newsletters/People";
import { DocumentList, NewDocument } from "./Quotes";

export function CustomerDetail() {
  return <OwnersOnly title="Customer"><Customer /></OwnersOnly>;
}

/** Everything that shows this customer, refreshed after a change. */
function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["customers", "calls", "approvals", "leads", "tasks", "appointments", "documents", "newsletters", "dashboard"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

function Customer() {
  const { id = "" } = useParams();
  const { api, key } = useBusiness();
  const customer = useQuery({ queryKey: [...key, "customers", id], queryFn: () => api.get<CustomerItem>(`/customers/${id}`) });
  if (!customer.data) return <Loading error={customer.error} retry={customer.refetch} />;
  const c = customer.data;
  if (c.merged_into_id) {
    return (
      <p>
        This record was merged into another, with its calls, contacts and notes.{" "}
        <Link to={`/customers/${c.merged_into_id}`} className="font-medium text-accent underline">Open the customer it became</Link>
      </p>
    );
  }
  return (
    <div className="space-y-8">
      <header>
        <p className="text-lg font-medium">{name(c)}</p>
        <p className="text-sm text-muted">
          {c.source === "phone" ? "First called" : "Added"} <time dateTime={c.first_seen_at}>{when.format(new Date(c.first_seen_at))}</time>
          {" · "}{c.calls === 1 ? "1 call" : `${c.calls} calls`}
        </p>
      </header>
      <Details customer={c} />
      <Contacts customer={c} />
      <CustomerNewsletters id={c.id} />
      <CustomerLeads customer={c} />
      <CustomerTasks customer={c} />
      <CustomerAppointments customer={c} />
      <CustomerDocuments customer={c} />
      <Notes id={c.id} />
      <section aria-labelledby="calls">
        <h2 id="calls" className="mb-2 font-medium">Calls</h2>
        <Calls id={c.id} />
      </section>
      <Merge customer={c} />
    </div>
  );
}

function Details({ customer }: { customer: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const save = useMutation({
    mutationFn: (body: Record<string, string>) => api.patch<CustomerItem>(`/customers/${customer.id}`, body),
    onSuccess: () => { void refresh(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate({ display_name: String(form.get("display_name")), address: String(form.get("address")) });
  };
  return (
    <section aria-labelledby="details">
      <h2 id="details" className="mb-2 font-medium">Details</h2>
      <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
        <Field label="Name" name="display_name" maxLength={200} defaultValue={customer.display_name ?? ""} autoComplete="off" />
        <TextArea label="Address (optional)" name="address" maxLength={500} rows={2} defaultValue={customer.address ?? ""} />
        <FormError error={save.error} />
        <SaveBar pending={save.isPending} saved={save.isSuccess} />
      </form>
    </section>
  );
}

function Contacts({ customer }: { customer: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const add = useMutation({
    mutationFn: (body: { kind: string; value: string }) => api.post<CustomerItem>(`/customers/${customer.id}/contacts`, body),
    onSuccess: () => { void refresh(); },
  });
  const remove = useMutation({
    mutationFn: (contactId: string) => api.delete(`/customers/${customer.id}/contacts/${contactId}`),
    onSuccess: () => { void refresh(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    add.mutate({ kind: String(data.get("kind")), value: String(data.get("value")) }, { onSuccess: () => form.reset() });
  };
  return (
    <section aria-labelledby="contacts">
      <h2 id="contacts" className="mb-2 font-medium">Phone numbers and email</h2>
      <div className="rounded-lg border border-line bg-surface p-5">
        {customer.contacts.length === 0 ? <p className="mb-4 text-muted">None yet.</p> : (
          <ul className="mb-4">
            {customer.contacts.map((x) => (
              <li key={x.id} className="flex min-h-11 items-center gap-4 border-b border-line last:border-0">
                <span className="min-w-0 flex-1 break-words">{x.value}</span>
                <button type="button" className={textButton} disabled={remove.isPending}
                  aria-label={`Remove ${x.value}`} onClick={() => remove.mutate(x.id)}>Remove</button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={submit} className="grid grid-cols-1 gap-x-4 sm:grid-cols-[10rem_1fr_auto] sm:items-end">
          <Select label="Add" name="kind" options={[{ value: "phone", label: "Phone" }, { value: "email", label: "Email" }]} />
          <Field label="Number or address" name="value" maxLength={254} autoComplete="off" />
          <button type="submit" disabled={add.isPending} className={`${quiet} mb-4`}>Add</button>
        </form>
        <FormError error={add.error ?? remove.error} />
        {contacts(customer, "phone").length > 0 && (
          <p className="text-sm text-muted">Calls from these numbers are added to this customer. A call from a number you remove starts a new customer.</p>
        )}
      </div>
    </section>
  );
}

function Notes({ id }: { id: string }) {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "customers", id, "notes"];
  const notes = useQuery({ queryKey, queryFn: () => api.get<CustomerNote[]>(`/customers/${id}/notes`) });
  const add = useMutation({
    mutationFn: (body: string) => api.post<CustomerNote[]>(`/customers/${id}/notes`, { body }),
    onSuccess: (latest) => queryClient.setQueryData(queryKey, latest),
  });
  const remove = useMutation({
    mutationFn: (noteId: string) => api.delete(`/customers/${id}/notes/${noteId}`),
    onSuccess: () => queryClient.invalidateQueries({ queryKey }),
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    add.mutate(String(new FormData(form).get("body")), { onSuccess: () => form.reset() });
  };
  return (
    <section aria-labelledby="notes">
      <h2 id="notes" className="mb-2 font-medium">Notes</h2>
      <div className="rounded-lg border border-line bg-surface p-5">
        <form onSubmit={submit}>
          <TextArea label="New note" name="body" required hint="For you and your admins only. The assistant never sees notes." />
          <FormError error={add.error ?? remove.error} />
          <button type="submit" disabled={add.isPending} className={quiet}>Add note</button>
        </form>
        {!notes.data ? <Loading error={notes.error} retry={notes.refetch} /> : (
          <ul className="mt-4">
            {notes.data.map((n) => (
              <li key={n.id} className="border-t border-line py-3">
                <p className="whitespace-pre-wrap break-words">{n.body}</p>
                <p className="mt-1 flex flex-wrap items-center gap-x-4 text-sm text-muted">
                  <span>{n.written_by ?? "A former team member"} · <time dateTime={n.written_at}>{when.format(new Date(n.written_at))}</time></span>
                  <button type="button" className={textButton} disabled={remove.isPending}
                    onClick={() => { if (window.confirm("Delete this note? It can’t be brought back.")) remove.mutate(n.id); }}>Delete</button>
                </p>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}

function CustomerLeads({ customer }: { customer: CustomerItem }) {
  const { api, key } = useBusiness();
  const [adding, setAdding] = useState(false);
  const leads = useQuery({ queryKey: [...key, "leads", "customer", customer.id], queryFn: () => api.get<Lead[]>(`/leads?customer_id=${customer.id}`) });
  return (
    <section aria-labelledby="leads">
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 id="leads" className="font-medium">Leads</h2>
        {!adding && <button type="button" className={textButton} onClick={() => setAdding(true)}>Add a lead</button>}
      </div>
      {adding && <div className="mb-4"><NewLead customer={customer} close={() => setAdding(false)} /></div>}
      {leads.data ? <LeadList leads={leads.data} empty="No leads." /> : <Loading error={leads.error} retry={leads.refetch} />}
    </section>
  );
}

function CustomerTasks({ customer }: { customer: CustomerItem }) {
  const { api, key } = useBusiness();
  const [adding, setAdding] = useState(false);
  const tasks = useQuery({ queryKey: [...key, "tasks", "customer", customer.id], queryFn: () => api.get<Task[]>(`/tasks?status=open&customer_id=${customer.id}`) });
  return (
    <section aria-labelledby="tasks">
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 id="tasks" className="font-medium">Tasks to do</h2>
        {!adding && <button type="button" className={textButton} onClick={() => setAdding(true)}>Add a task</button>}
      </div>
      {adding && <div className="mb-4"><NewTask customer={customer} close={() => setAdding(false)} /></div>}
      {tasks.data ? <TaskList tasks={tasks.data} empty="Nothing to do." /> : <Loading error={tasks.error} retry={tasks.refetch} />}
    </section>
  );
}

function CustomerAppointments({ customer }: { customer: CustomerItem }) {
  const { api, key } = useBusiness();
  const [adding, setAdding] = useState(false);
  const appointments = useQuery({
    queryKey: [...key, "appointments", "customer", customer.id],
    queryFn: () => api.get<Appointment[]>(`/appointments?customer_id=${customer.id}`),
  });
  return (
    <section aria-labelledby="appointments">
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 id="appointments" className="font-medium">Appointments</h2>
        {!adding && <button type="button" className={textButton} onClick={() => setAdding(true)}>Add an appointment</button>}
      </div>
      {adding && <div className="mb-4"><NewAppointment customer={customer} close={() => setAdding(false)} /></div>}
      {appointments.data
        ? <AppointmentList appointments={appointments.data} empty="None yet." showDay showCustomer={false} />
        : <Loading error={appointments.error} retry={appointments.refetch} />}
    </section>
  );
}

function CustomerDocuments({ customer }: { customer: CustomerItem }) {
  const { api, key } = useBusiness();
  const [adding, setAdding] = useState(false);
  const documents = useQuery({
    queryKey: [...key, "documents", "customer", customer.id],
    queryFn: () => api.get<BillingDocument[]>(`/documents?customer_id=${customer.id}`),
  });
  return (
    <section aria-labelledby="documents">
      <div className="mb-2 flex items-baseline justify-between gap-4">
        <h2 id="documents" className="font-medium">Quotes and invoices</h2>
        {!adding && <button type="button" className={textButton} onClick={() => setAdding(true)}>New quote</button>}
      </div>
      {adding && <div className="mb-4"><NewDocument kind="quote" customer={customer} close={() => setAdding(false)} /></div>}
      {documents.data
        ? <DocumentList documents={documents.data} empty="None yet." showCustomer={false} />
        : <Loading error={documents.error} retry={documents.refetch} />}
    </section>
  );
}

function Calls({ id }: { id: string }) {
  const { api, key } = useBusiness();
  const calls = useQuery({ queryKey: [...key, "calls", "customer", id], queryFn: () => api.get<CallItem[]>(`/calls?customer_id=${id}`) });
  return calls.data ? <CallList calls={calls.data} empty="No calls." /> : <Loading error={calls.error} retry={calls.refetch} />;
}

/** Choose a duplicate, then confirm: its contacts, calls, requests and notes move here. */
function Merge({ customer }: { customer: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [q, setQ] = useState("");
  const [chosen, setChosen] = useState<CustomerItem | null>(null);
  const found = useCustomers(q);
  const merge = useMutation({
    mutationFn: (otherId: string) => api.post<CustomerItem>(`/customers/${customer.id}/merge`, { other_id: otherId }),
    onSuccess: () => { setChosen(null); setQ(""); void refresh(); },
  });
  const others = q.trim() ? (found.data ?? []).filter((c) => c.id !== customer.id).slice(0, 8) : [];
  return (
    <section aria-labelledby="merge">
      <h2 id="merge" className="mb-2 font-medium">Merge a duplicate</h2>
      <div className="rounded-lg border border-line bg-surface p-5">
        {merge.isSuccess && <p role="status" className="mb-4 text-sm text-good">Merged.</p>}
        {chosen ? (
          <div>
            <p className="mb-4">
              Move everything from <span className="font-medium">{name(chosen)}</span> to <span className="font-medium">{name(customer)}</span>:
              their phone numbers, email, {chosen.calls === 1 ? "1 call" : `${chosen.calls} calls`}, requests and notes?
              The name and address here are kept. This can’t be undone.
            </p>
            <FormError error={merge.error} />
            <div className="flex gap-3">
              <button type="button" className={button} disabled={merge.isPending} onClick={() => merge.mutate(chosen.id)}>
                {merge.isPending ? "One moment…" : "Merge"}
              </button>
              <button type="button" className={quiet} onClick={() => setChosen(null)}>Cancel</button>
            </div>
          </div>
        ) : (
          <>
            <label htmlFor="duplicate-search" className="mb-1 block text-sm font-medium">Find the duplicate</label>
            <input id="duplicate-search" type="search" value={q} onChange={(e) => setQ(e.target.value)} maxLength={200}
              placeholder="Name, phone number or email" className="min-h-11 w-full rounded-md border border-line bg-canvas px-3 text-base" />
            {q.trim() && found.data && (
              others.length === 0 ? <p className="mt-3 text-muted">No other customer matches.</p> : (
                <ul className="mt-3">
                  {others.map((c) => (
                    <li key={c.id} className="flex min-h-11 items-center gap-4 border-b border-line last:border-0">
                      <span className="min-w-0 flex-1 truncate">{name(c)}{c.contacts[0] && <span className="text-muted"> · {c.contacts[0].value}</span>}</span>
                      <button type="button" className={textButton} onClick={() => setChosen(c)}>Choose</button>
                    </li>
                  ))}
                </ul>
              )
            )}
          </>
        )}
      </div>
    </section>
  );
}
