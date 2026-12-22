import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, Select, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { Appointment, BookingSettings, CustomerItem, Service } from "../../services/api";
import { OwnersOnly } from "../calls/OwnersOnly";
import { CalendarSync } from "./CalendarSync";
import { button, CustomerPicker, quiet } from "./Customers";
import { fromInput, toInput } from "./Tasks";

const day = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric" });
const clock = new Intl.DateTimeFormat("en-US", { hour: "numeric", minute: "2-digit" });
const shortTime = new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
const OTHER = "other";

const query = (params: Record<string, string>) => `/appointments?${new URLSearchParams(params)}`;

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all(["appointments", "dashboard"].map((k) => queryClient.invalidateQueries({ queryKey: [...key, k] })));
}

export function Calendar() {
  return <OwnersOnly title="Calendar"><Diary /></OwnersOnly>;
}

function Diary() {
  const { api, key } = useBusiness();
  const [adding, setAdding] = useState(false);
  // Fixed when the page opens, so the queries keep one key.
  const [since] = useState(() => {
    const midnight = new Date();
    midnight.setHours(0, 0, 0, 0);
    return { now: new Date().toISOString(), today: midnight.toISOString() };
  });
  const waiting = useQuery({
    queryKey: [...key, "appointments", "pending", since.now],
    queryFn: () => api.get<Appointment[]>(query({ status: "pending", starts_from: since.now })),
  });
  const coming = useQuery({
    queryKey: [...key, "appointments", "confirmed", since.today],
    queryFn: () => api.get<Appointment[]>(query({ status: "confirmed", starts_from: since.today })),
  });
  return (
    <div className="space-y-8">
      <p className="text-muted">
        Free times come from your opening hours, closures, service lengths and buffer, and from your own calendar if you connect it
        below. On a call, the assistant can hold a free time for you to approve or decline here. Customers are
        emailed about their appointments only if you turn that on under <Link to="/email" className="text-accent underline">Email</Link>.
        Otherwise, please let them know yourself.
      </p>
      <section aria-labelledby="waiting">
        <h2 id="waiting" className="mb-2 font-medium">Waiting for your approval</h2>
        {!waiting.data ? <Loading error={waiting.error} retry={waiting.refetch} /> : (
          <AppointmentList appointments={waiting.data} empty="Nothing is waiting." showDay />
        )}
      </section>
      <section aria-labelledby="coming">
        <div className="mb-2 flex items-baseline justify-between gap-4">
          <h2 id="coming" className="font-medium">Coming up</h2>
          {!adding && <button type="button" className={button} onClick={() => setAdding(true)}>Add an appointment</button>}
        </div>
        {adding && <div className="mb-4"><NewAppointment close={() => setAdding(false)} /></div>}
        {!coming.data ? <Loading error={coming.error} retry={coming.refetch} /> : <Days appointments={coming.data} />}
      </section>
      <CalendarSync />
      <Settings />
    </div>
  );
}

function Days({ appointments }: { appointments: Appointment[] }) {
  if (appointments.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">Nothing booked.</p>;
  const days = new Map<string, Appointment[]>();
  for (const a of appointments) {
    const label = day.format(new Date(a.starts_at));
    days.set(label, [...(days.get(label) ?? []), a]);
  }
  return (
    <div className="space-y-4">
      {[...days].map(([label, list]) => (
        <div key={label}>
          <h3 className="mb-1 text-sm font-medium text-muted">{label}</h3>
          <AppointmentList appointments={list} empty="" />
        </div>
      ))}
    </div>
  );
}

const statusLabel: Record<Appointment["status"], string> = {
  pending: "Waiting for approval", confirmed: "Confirmed", declined: "Declined", cancelled: "Cancelled",
};

export function AppointmentList({ appointments, empty, showDay = false, showCustomer = true }: {
  appointments: Appointment[]; empty: string; showDay?: boolean; showCustomer?: boolean;
}) {
  if (appointments.length === 0) return <p className="rounded-lg border border-line bg-surface p-5 text-muted">{empty}</p>;
  return (
    <ul className="rounded-lg border border-line bg-surface px-5 py-1">
      {appointments.map((a) => <AppointmentRow key={a.id} appointment={a} showDay={showDay} showCustomer={showCustomer} />)}
    </ul>
  );
}

function AppointmentRow({ appointment: a, showDay, showCustomer }: { appointment: Appointment; showDay: boolean; showCustomer: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [editing, setEditing] = useState(false);
  const act = useMutation({
    mutationFn: ({ path, body }: { path: string; body?: object }) => api.post<Appointment>(`/appointments/${a.id}/${path}`, body ?? {}),
    onSuccess: () => { void refresh(); },
  });
  const save = useMutation({
    mutationFn: (body: object) => api.patch<Appointment>(`/appointments/${a.id}`, body),
    onSuccess: () => { setEditing(false); void refresh(); },
  });
  const start = new Date(a.starts_at);
  const active = a.status === "pending" || a.status === "confirmed";
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const body: Record<string, string | null> = { title: String(form.get("title")), notes: String(form.get("notes")) };
    if (String(form.get("starts_at")) !== toInput(a.starts_at)) body.starts_at = fromInput(form.get("starts_at"));
    save.mutate(body);
  };
  return (
    <li className="border-b border-line py-3 last:border-0">
      <div className="flex flex-wrap items-start gap-x-4 gap-y-2">
        <span className="w-40 shrink-0 tabular-nums">
          <time dateTime={a.starts_at}>{showDay ? shortTime.format(start) : clock.format(start)}</time>
          {" – "}<time dateTime={a.ends_at}>{clock.format(new Date(a.ends_at))}</time>
        </span>
        <span className="min-w-0 flex-1">
          <span className={`block break-words font-medium ${active ? "" : "text-muted line-through"}`}>{a.title}</span>
          {a.notes && <span className="block whitespace-pre-wrap break-words text-sm">{a.notes}</span>}
          <span className="flex flex-wrap gap-x-3 text-sm text-muted">
            {a.status !== "confirmed" && <span>{statusLabel[a.status]}</span>}
            {showCustomer && a.customer_id && <Link to={`/customers/${a.customer_id}`} className="text-accent underline">{a.customer_name ?? "Customer"}</Link>}
            {a.call_id && <Link to={`/calls/${a.call_id}`} className="text-accent underline">Held on a call</Link>}
          </span>
        </span>
        {a.status === "pending" && (
          <span className="flex gap-3">
            <button type="button" className={quiet} disabled={act.isPending} onClick={() => act.mutate({ path: "decision", body: { decision: "approved" } })}>Approve</button>
            <button type="button" className={quiet} disabled={act.isPending} onClick={() => act.mutate({ path: "decision", body: { decision: "declined" } })}>Decline</button>
          </span>
        )}
        {a.status === "confirmed" && !editing && <button type="button" className={textButton} onClick={() => setEditing(true)}>Change</button>}
      </div>
      {editing && (
        <form onSubmit={submit} className="mt-3">
          <Field label="Title" name="title" maxLength={200} defaultValue={a.title} autoComplete="off" />
          <Field label="Starts" name="starts_at" type="datetime-local" defaultValue={toInput(a.starts_at)} hint="Keeps its length. In this computer’s time zone" />
          <TextArea label="Notes (optional)" name="notes" rows={2} defaultValue={a.notes ?? ""} />
          <FormError error={save.error ?? act.error} />
          <div className="flex flex-wrap gap-3">
            <button type="submit" className={quiet} disabled={save.isPending}>Save</button>
            <button type="button" className={textButton} onClick={() => setEditing(false)}>Keep as it was</button>
            <span className="flex-1" />
            <button type="button" className={textButton} disabled={act.isPending}
              onClick={() => { if (window.confirm("Cancel this appointment? Its time becomes free. The customer is told only if your email rules say so.")) act.mutate({ path: "cancel" }); }}>
              Cancel appointment
            </button>
          </div>
        </form>
      )}
      {!editing && <FormError error={act.error} />}
    </li>
  );
}

/** Confirmed at once: the owner is the one booking it. */
export function NewAppointment({ close, customer }: { close: () => void; customer?: CustomerItem }) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const [chosen, setChosen] = useState<CustomerItem | null>(customer ?? null);
  const [serviceId, setServiceId] = useState(OTHER);
  const [start, setStart] = useState("");
  const services = useQuery({ queryKey: [...key, "services"], queryFn: () => api.get<Service[]>("/services") });
  const timed = (services.data ?? []).filter((s) => s.active && s.duration_minutes);
  const free = useQuery({
    queryKey: [...key, "appointments", "free", serviceId],
    queryFn: () => api.get<{ minutes: number; times: string[] }>(`/appointments/free-times?service_id=${serviceId}`),
    enabled: serviceId !== OTHER,
  });
  const create = useMutation({
    mutationFn: (body: object) => api.post<Appointment>("/appointments", body),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const common = { starts_at: fromInput(form.get("starts_at")), notes: String(form.get("notes")), customer_id: chosen?.id ?? null };
    create.mutate(serviceId === OTHER
      ? { ...common, title: String(form.get("title")), minutes: Number(form.get("minutes")) }
      : { ...common, service_id: serviceId });
  };
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">Add an appointment</h2>
      <Select label="What" name="service" value={serviceId} onChange={(e) => setServiceId(e.target.value)}
        options={[...timed.map((s) => ({ value: s.id, label: `${s.name} (${s.duration_minutes} min)` })), { value: OTHER, label: "Something else" }]} />
      {serviceId === OTHER && (
        <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
          <Field label="Title" name="title" maxLength={200} autoComplete="off" />
          <Field label="Length in minutes" name="minutes" type="number" min={5} max={1440} step={5} defaultValue={60} />
        </div>
      )}
      <Field label="Starts" name="starts_at" type="datetime-local" value={start} onChange={(e) => setStart(e.target.value)}
        hint="Any time you choose, even outside your hours. In this computer’s time zone" />
      {serviceId !== OTHER && free.data && (
        <div className="mb-4">
          <p className="mb-1 text-sm font-medium">Free times the assistant would offer</p>
          {free.data.times.length === 0 ? <p className="text-sm text-muted">None in the next seven days.</p> : (
            <ul className="flex flex-wrap gap-2">
              {free.data.times.slice(0, 12).map((t) => (
                <li key={t}><button type="button" className={quiet} onClick={() => setStart(toInput(t))}>{shortTime.format(new Date(t))}</button></li>
              ))}
            </ul>
          )}
        </div>
      )}
      {!customer && <CustomerPicker chosen={chosen} choose={setChosen} />}
      <TextArea label="Notes (optional)" name="notes" rows={2} />
      <FormError error={create.error} />
      <div className="flex gap-3">
        <button type="submit" disabled={create.isPending} className={button}>{create.isPending ? "One moment…" : "Add appointment"}</button>
        <button type="button" onClick={close} className={quiet}>Cancel</button>
      </div>
    </form>
  );
}

function Settings() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const settings = useQuery({ queryKey: [...key, "appointments", "settings"], queryFn: () => api.get<BookingSettings>("/appointments/settings") });
  const [saved, setSaved] = useState(false);
  const save = useMutation({
    mutationFn: (body: BookingSettings) => api.put<BookingSettings>("/appointments/settings", body),
    onSuccess: () => { setSaved(true); void queryClient.invalidateQueries({ queryKey: [...key, "appointments"] }); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setSaved(false);
    save.mutate({ buffer_minutes: Number(form.get("buffer_minutes")), booking_days_ahead: Number(form.get("booking_days_ahead")) });
  };
  return (
    <section aria-labelledby="booking-settings">
      <h2 id="booking-settings" className="mb-2 font-medium">Booking settings</h2>
      {!settings.data ? <Loading error={settings.error} retry={settings.refetch} /> : (
        <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            <Field label="Minutes kept free after each appointment" name="buffer_minutes" type="number" min={0} max={240} step={5}
              defaultValue={settings.data.buffer_minutes} hint="For travel or clearing up. Applies to appointments made from now on" />
            <Field label="Days ahead the assistant may offer" name="booking_days_ahead" type="number" min={1} max={365}
              defaultValue={settings.data.booking_days_ahead} />
          </div>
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
