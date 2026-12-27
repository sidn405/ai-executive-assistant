import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useDeferredValue, useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Checkbox, Field, FormError, SaveBar, Select, TextArea, textButton } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { AgreedInput, CallingRules, CallPerson, CallSubject, OutboundCall, OutboundCallInput, OutboundCalls } from "../../services/api";
import { planNames } from "../../services/planNames";
import { OwnersOnly } from "../calls/OwnersOnly";
import { when } from "../calls/parts";
import { button, quiet } from "../customers/Customers";

type Purpose = OutboundCall["purpose"];

const purposes: Record<Purpose, string> = {
  appointment: "Arrange a date or time for an appointment",
  invoice: "Remind them of an unpaid invoice",
  information: "Ask for missing information or documents",
  other: "Something else you describe",
};
const statuses: Record<OutboundCall["status"], string> = {
  waiting: "Waiting", approved: "Approved", dialling: "Calling", answered: "On the call", done: "Answered",
  missed: "Not reached", failed: "Failed", stopped: "Not made", cancelled: "Cancelled",
};
const card = "rounded-lg border border-line bg-surface p-5";
const SHOWN = 500; // the server lists this many
const day = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", year: "numeric" });
const phoneText = (n: string) => n.replace(/^\+1(\d{3})(\d{3})(\d{4})$/, "($1) $2-$3");
const place = (zone: string) => zone.replace(/^.*\//, "").replaceAll("_", " ");
const theirTime = (iso: string, timeZone: string) =>
  new Intl.DateTimeFormat("en-US", { weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit", timeZone }).format(new Date(iso));

const read = (event: FormEvent<HTMLFormElement>) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  return (field: string) => String(form.get(field) ?? "").trim();
};

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => Promise.all([
    queryClient.invalidateQueries({ queryKey: [...key, "outbound"] }),
    queryClient.invalidateQueries({ queryKey: [...key, "dashboard"] }),
  ]);
}

export function Outbound() {
  return <OwnersOnly title="Outbound Calls"><Board /></OwnersOnly>;
}

function Board() {
  const { api, key, business } = useBusiness();
  const found = useQuery({
    queryKey: [...key, "outbound", "calls"], queryFn: () => api.get<OutboundCalls>("/outbound-calls"),
    // While a call is on its way, or its time has come.
    refetchInterval: (query) => query.state.data?.calls.some((c) =>
      !c.unheard && (c.status === "dialling" || c.status === "answered" || (c.status === "approved" && new Date(c.due_at ?? 0) <= new Date()))) ? 4000 : false,
  });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { available, practice, included, plans, line, rules, timezones, calls } = found.data;
  const owner = business.role === "owner";
  const ready = available && included && line !== null;
  const waiting = calls.filter((c) => c.status === "waiting");
  const approved = calls.filter((c) => c.status === "approved");
  const past = calls.filter((c) => c.status !== "waiting" && c.status !== "approved");
  return (
    <div className="space-y-8">
      <p className="text-muted">
        Your assistant can call a customer for you. It calls only people who agreed, only for a reason you give, only in calling hours where they are,
        and only after the owner approves that one call. It never calls to sell or advertise.
      </p>
      {!available && <p className="rounded-lg border border-warn p-4">Calls to customers aren’t switched on for this site yet, so nobody can be called. You can already record who agrees.</p>}
      {available && practice && <p className="rounded-lg border border-warn p-4">[MOCK] This is a practice line. Nobody’s phone rings.</p>}
      {available && !included && (
        <p className="rounded-lg border border-warn p-4">
          Calls to customers come with {planNames(plans)}.{" "}
          {owner && <Link to="/billing" className="text-accent underline">See plans</Link>}
        </p>
      )}
      {available && included && line === null && (
        <p className="rounded-lg border border-warn p-4">Your assistant needs a phone number of its own first. See <Link to="/receptionist" className="text-accent underline">Telephone Receptionist</Link>.</p>
      )}
      {ready && line && <p className="text-muted">Customers see calls from {phoneText(line)}. Talking time counts toward your plan’s call minutes.</p>}
      {!owner && <ReadOnlyNote only="You can record who agreed and prepare calls. Only the owner can approve one." />}

      <section aria-labelledby="waiting">
        <h2 id="waiting" className="mb-3 font-medium">Waiting for approval</h2>
        {waiting.length === 0 ? <p className={`${card} text-muted`}>No calls are waiting.</p> : (
          <ul className="space-y-4">{waiting.map((c) => <li key={c.id} className={card}><Waiting call={c} owner={owner} /></li>)}</ul>
        )}
      </section>

      {approved.length > 0 && (
        <section aria-labelledby="approved">
          <h2 id="approved" className="mb-3 font-medium">Approved, not made yet</h2>
          <ul className="space-y-4">{approved.map((c) => <li key={c.id} className={card}><Approved call={c} /></li>)}</ul>
        </section>
      )}

      <People ready={ready} owner={owner} timezones={timezones} />
      <Hours rules={rules} owner={owner} />

      {past.length > 0 && (
        <section aria-labelledby="past">
          <h2 id="past" className="mb-3 font-medium">Past calls</h2>
          <ul className="rounded-lg border border-line bg-surface px-5 py-1">{past.map((c) => <Past key={c.id} call={c} />)}</ul>
        </section>
      )}
    </div>
  );
}

const named = (c: OutboundCall) => c.customer_name ?? phoneText(c.number);

function About({ call: c }: { call: OutboundCall }) {
  return (
    <>
      <h3 className="font-medium break-words">{named(c)} <span className="font-normal text-muted">{phoneText(c.number)}</span></h3>
      <p>{purposes[c.purpose]}</p>
      {c.about && <p className="text-sm break-words text-muted">{c.about}</p>}
      {c.objective && <p className="my-2 break-words whitespace-pre-wrap">“{c.objective}”</p>}
    </>
  );
}

function useCancel(c: OutboundCall) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  return useMutation({ mutationFn: () => api.post(`/outbound-calls/${c.id}/cancel`, {}), onSettled: () => refresh() });
}

function Waiting({ call: c, owner }: { call: OutboundCall; owner: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const approve = useMutation({
    mutationFn: () => api.post(`/outbound-calls/${c.id}/approve`, { seen: c.seen }),
    onSettled: () => refresh(), // refused because it changed: show how it is now
  });
  const cancel = useCancel(c);
  const busy = approve.isPending || cancel.isPending;
  return (
    <>
      <About call={c} />
      {c.opening && (
        <div className="my-3 rounded-md border border-line p-3 text-sm">
          <p className="font-medium">It opens with</p>
          <p className="break-words">{c.opening}</p>
          <p className="mt-2 text-muted">It says why it is calling only once the customer says it is them.</p>
        </div>
      )}
      {c.problem && <p className="mb-3 text-sm text-warn">{c.problem}</p>}
      <FormError error={approve.error ?? cancel.error} />
      <div className="flex flex-wrap items-center gap-3">
        {owner && <button type="button" className={button} disabled={busy || c.problem !== null} onClick={() => approve.mutate()} aria-label={`Approve the call to ${named(c)}`}>{approve.isPending ? "One moment…" : "Approve this call"}</button>}
        <button type="button" className={textButton} disabled={busy} onClick={() => cancel.mutate()} aria-label={`Cancel the call to ${named(c)}`}>Cancel</button>
      </div>
    </>
  );
}

function Approved({ call: c }: { call: OutboundCall }) {
  const cancel = useCancel(c);
  const soon = c.due_at !== null && new Date(c.due_at) <= new Date();
  return (
    <>
      <About call={c} />
      <p className="my-2 text-sm">
        {soon ? "Calling in a moment." : c.due_at && c.timezone && `Will be called ${theirTime(c.due_at, c.timezone)}, their time (${place(c.timezone)}).`}
      </p>
      <FormError error={cancel.error} />
      <button type="button" className={textButton} disabled={cancel.isPending} onClick={() => cancel.mutate()} aria-label={`Cancel the call to ${named(c)}`}>Cancel</button>
    </>
  );
}

function Past({ call: c }: { call: OutboundCall }) {
  return (
    <li className="border-b border-line py-3 last:border-0">
      <p className="font-medium break-words">{named(c)}</p>
      <p className="text-sm text-muted">
        <span className={c.status === "failed" ? "font-medium text-bad" : undefined}>{c.unheard ? "Not known" : statuses[c.status]}</span>
        {" · "}{when.format(new Date(c.dialled_at ?? c.created_at))} · {purposes[c.purpose]}
      </p>
      {c.unheard ? <p className="text-sm">The call was started, but we never heard how it went. It isn’t tried again by itself.</p> : c.reason && <p className="text-sm">{c.reason}</p>}
      {c.call_id && <Link to={`/calls/${c.call_id}`} className="text-sm text-accent underline">Read what was said<span className="sr-only"> with {named(c)}</span></Link>}
    </li>
  );
}

function standing(p: CallPerson) {
  if (p.state === "agreed") return `Agreed ${p.agreed_at ? day.format(new Date(p.agreed_at)) : ""}: ${p.how}. Calling hours are ${place(p.timezone ?? "")} time`;
  const on = p.ended_at ? day.format(new Date(p.ended_at)) : "";
  if (p.state === "stopped") return `Asked for no more calls on ${on}`;
  if (p.state === "removed") return `You took them off ${on}`;
  return "Hasn’t agreed";
}

function People({ ready, owner, timezones }: { ready: boolean; owner: boolean; timezones: string[] }) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const [q, setQ] = useState("");
  const search = useDeferredValue(q.trim());
  const [open, setOpen] = useState<string | null>(null);
  const people = useQuery({
    queryKey: [...key, "outbound", "people", search],
    queryFn: () => api.get<CallPerson[]>(`/outbound-calls/people${search ? `?q=${encodeURIComponent(search)}` : ""}`),
    placeholderData: (previous) => previous,
  });
  const remove = useMutation({ mutationFn: (number: string) => api.post("/outbound-calls/people/remove", { number }), onSuccess: () => refresh() });
  const close = () => setOpen(null);
  return (
    <section aria-labelledby="people">
      <h2 id="people" className="mb-2 font-medium">Who agreed to calls</h2>
      <p className="mb-4 text-muted">
        Ask first, and say that an AI assistant will be calling. Being a customer isn’t enough by itself. Anyone can stop these calls by saying so or by pressing 9.
      </p>
      <Field label="Find a customer (optional)" name="q" type="search" required={false} value={q} onChange={(e) => setQ(e.target.value)} autoComplete="off" hint="Part of a name or phone number" />
      {!people.data ? <Loading error={people.error} retry={people.refetch} /> : people.data.length === 0 ? (
        <p className={`${card} text-muted`}>{search ? "Nobody matches." : "No customers with a phone number yet."}</p>
      ) : (
        <ul className="max-h-[40rem] overflow-y-auto rounded-lg border border-line bg-surface px-5 py-1">
          {people.data.map((p) => {
            const name = p.name ?? phoneText(p.number);
            return (
              <li key={p.number} className="border-b border-line py-3 last:border-0">
                <div className="flex flex-wrap items-start justify-between gap-x-4">
                  <div className="min-w-0 flex-1 basis-64">
                    <p className="break-words"><Link to={`/customers/${p.customer_id}`} className="font-medium hover:text-accent">{p.name ?? "Name not given"}</Link> <span className="text-muted">{phoneText(p.number)}</span></p>
                    <p className="text-sm break-words text-muted">{standing(p)}</p>
                  </div>
                  {open !== p.number && (
                    <div className="flex flex-wrap gap-3">
                      {p.state === "agreed" ? (
                        <>
                          {ready && <button type="button" className={quiet} onClick={() => setOpen(p.number)} aria-label={`Prepare a call to ${name}`}>Prepare a call</button>}
                          <button type="button" className={textButton} disabled={remove.isPending} onClick={() => remove.mutate(p.number)} aria-label={`Take ${name} off the list`}>Take off</button>
                        </>
                      ) : (p.state !== "stopped" || owner) && (
                        <button type="button" className={textButton} onClick={() => setOpen(p.number)} aria-label={`Record that ${name} agreed`}>{p.state === "stopped" ? "They agreed again" : "They agreed"}</button>
                      )}
                    </div>
                  )}
                </div>
                {open === p.number && (p.state === "agreed" ? <Prepare person={p} close={close} /> : <Record person={p} timezones={timezones} close={close} />)}
              </li>
            );
          })}
        </ul>
      )}
      {people.data?.length === SHOWN && <p className="mt-2 text-sm text-muted">Showing the first {SHOWN}. Search to find others.</p>}
      <FormError error={remove.error} />
    </section>
  );
}

function Record({ person: p, timezones, close }: { person: CallPerson; timezones: string[]; close: () => void }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const save = useMutation({ mutationFn: (body: AgreedInput) => api.post("/outbound-calls/people/agreed", body), onSuccess: () => { void refresh(); close(); } });
  const again = p.state === "stopped";
  return (
    <form aria-label={`Record that ${p.name ?? p.number} agreed`} className="mt-4 border-t border-line pt-4" onSubmit={(event) => {
      const text = read(event);
      save.mutate({ number: p.number, how: text("how"), timezone: text("timezone"), confirmed: true, again });
    }}>
      <Field label="How they agreed" name="how" maxLength={200} autoComplete="off" hint="Such as on a form they signed, with the date. Kept as your record" />
      <Select label="Where they are" name="timezone" required defaultValue={p.timezone ?? ""}
        options={[{ value: "", label: "Choose a time zone" }, ...timezones.map((z) => ({ value: z, label: place(z) }))]} />
      <Checkbox label="They agreed to calls from an AI assistant at this number" name="confirmed" required />
      {again && <Checkbox label="They had asked for no more calls, and have agreed again since" name="again" required />}
      <FormError error={save.error} />
      <div className="mt-2 flex flex-wrap gap-3">
        <button type="submit" className={button} disabled={save.isPending}>{save.isPending ? "One moment…" : "Save"}</button>
        <button type="button" className={quiet} onClick={close}>Cancel</button>
      </div>
    </form>
  );
}

function Prepare({ person: p, close }: { person: CallPerson; close: () => void }) {
  const { api, key } = useBusiness();
  const refresh = useRefresh();
  const [purpose, setPurpose] = useState<Purpose>("appointment");
  const [appointment, setAppointment] = useState("");
  const subjects = useQuery({ queryKey: [...key, "outbound", "subjects", p.customer_id], queryFn: () => api.get<CallSubject[]>(`/outbound-calls/subjects?customer_id=${p.customer_id}`) });
  const save = useMutation({ mutationFn: (body: OutboundCallInput) => api.post("/outbound-calls", body), onSuccess: () => { void refresh(); close(); } });
  if (!subjects.data) return <Loading error={subjects.error} retry={subjects.refetch} />;
  const of = (kind: CallSubject["kind"]) => subjects.data.filter((s) => s.kind === kind).map((s) => ({ value: s.id, label: s.text }));
  const invoices = of("invoice");
  const nothing = purpose === "invoice" && invoices.length === 0;
  const optional = purpose === "invoice" || (purpose === "appointment" && appointment !== "");
  return (
    <form aria-label={`Call to ${p.name ?? p.number}`} className="mt-4 border-t border-line pt-4" onSubmit={(event) => {
      const text = read(event);
      save.mutate({
        customer_id: p.customer_id, number: p.number, purpose, objective: text("objective") || null,
        appointment_id: text("appointment_id") || null, document_id: text("document_id") || null, not_selling: true,
      });
    }}>
      <Select label="Why call them" name="purpose" value={purpose} onChange={(e) => { setPurpose(e.target.value as Purpose); setAppointment(""); }}
        options={Object.entries(purposes).map(([value, label]) => ({ value, label }))} />
      {purpose === "appointment" && (
        <Select label="Which appointment" name="appointment_id" value={appointment} onChange={(e) => setAppointment(e.target.value)}
          options={[{ value: "", label: "A new one" }, ...of("appointment")]} />
      )}
      {purpose === "invoice" && (nothing ? <p className="mb-4 text-warn">They have no unpaid invoices.</p> : <Select label="Which invoice" name="document_id" options={invoices} />)}
      {!nothing && (
        <>
          <TextArea label={optional ? "Anything to add (optional)" : "What should it ask or tell them?"} name="objective" required={!optional} minLength={5} maxLength={500}
            hint="Claude checks this for selling before it is saved. Never put card numbers or passwords here" />
          <Checkbox label="This call doesn’t sell or advertise anything" name="not_selling" required />
        </>
      )}
      <FormError error={save.error} />
      <div className="mt-2 flex flex-wrap gap-3">
        {!nothing && <button type="submit" className={button} disabled={save.isPending}>{save.isPending ? "Checking…" : "Prepare for approval"}</button>}
        <button type="button" className={quiet} onClick={close}>Close</button>
      </div>
    </form>
  );
}

function Hours({ rules, owner }: { rules: CallingRules; owner: boolean }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const save = useMutation({ mutationFn: (body: CallingRules) => api.put("/outbound-calls/rules", body), onSuccess: () => refresh() });
  return (
    <section aria-labelledby="hours">
      <h2 id="hours" className="mb-2 font-medium">Calling hours</h2>
      <form className={card} onSubmit={(event) => {
        const text = read(event);
        save.mutate({ starts_at: text("starts_at"), ends_at: text("ends_at"), weekends: text("weekends") === "on", daily_most: Number(text("daily_most")) });
      }}>
        <p className="mb-4 text-sm text-muted">By the customer’s own clock, and never before 8 AM or after 8 PM. One number is called at most once a day and three times in 7 days.</p>
        <fieldset disabled={!owner}>
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-3">
            <Field label="From" name="starts_at" type="time" min="08:00" max="20:00" defaultValue={rules.starts_at.slice(0, 5)} />
            <Field label="Until" name="ends_at" type="time" min="08:00" max="20:00" defaultValue={rules.ends_at.slice(0, 5)} />
            <Field label="Most calls a day" name="daily_most" type="number" min={1} max={50} step={1} defaultValue={rules.daily_most} />
          </div>
          <Checkbox label="Also on Saturdays and Sundays" name="weekends" defaultChecked={rules.weekends} />
        </fieldset>
        <FormError error={save.error} />
        {owner && <SaveBar pending={save.isPending} saved={save.isSuccess}>Save hours</SaveBar>}
      </form>
    </section>
  );
}
