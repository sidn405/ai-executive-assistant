import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, Select, TextArea, textButton } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { CustomerEmail, CustomerItem, EmailRules } from "../../services/api";
import { button, CustomerPicker, quiet } from "../customers/Customers";
import { OwnersOnly } from "./OwnersOnly";
import { when } from "./parts";

type Rule = keyof EmailRules;
type Mode = EmailRules[Rule];

const ruleLabels: Record<Rule, string> = {
  appointment_confirmed: "When an appointment is confirmed",
  appointment_changed: "When an appointment is moved, cancelled or declined",
  appointment_reminder: "The day before an appointment",
};
const modes: { value: Mode; label: string }[] = [
  { value: "off", label: "Off: send nothing" },
  { value: "draft", label: "Make a draft for me to check" },
  { value: "send", label: "Send automatically" },
];
const kinds: Record<CustomerEmail["category"], string> = {
  owner: "Written by you",
  assistant: "Drafted by your assistant on a call",
  payment_link: "Payment link a caller asked for",
  appointment_confirmed: "Appointment confirmed",
  appointment_changed: "Appointment changed",
  appointment_reminder: "Appointment reminder",
  automation: "Written by an automation",
};

function useRefresh() {
  const { key } = useBusiness();
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: [...key, "emails"] });
}

export function Email() {
  return <OwnersOnly title="Email"><EmailBoard /></OwnersOnly>;
}

function EmailBoard() {
  const { api, key } = useBusiness();
  const [status, setStatus] = useState<"waiting" | "sent">("waiting");
  const [writing, setWriting] = useState(false);
  const emails = useQuery({
    queryKey: [...key, "emails", status],
    queryFn: () => api.get<CustomerEmail[]>(`/emails?status=${status}`),
  });
  return (
    <div className="space-y-6">
      <p className="text-muted">
        Emails to your customers go out under your business’s name, and their replies come to the email address in your
        business details. Nothing is sent until you press Send, unless a rule below sends that kind of email for you.
      </p>
      <div className="flex flex-wrap items-center gap-2">
        <div role="group" aria-label="Show" className="flex gap-2">
          {(["waiting", "sent"] as const).map((s) => (
            <button key={s} type="button" aria-pressed={status === s} onClick={() => setStatus(s)}
              className={`min-h-11 rounded-md border px-4 text-sm font-medium ${status === s ? "border-accent text-accent" : "border-line"}`}>
              {s === "waiting" ? "Waiting for you" : "Sent"}
            </button>
          ))}
        </div>
        <span className="flex-1" />
        {!writing && <button type="button" className={button} onClick={() => setWriting(true)}>Write an email</button>}
      </div>
      {writing && <Compose close={() => setWriting(false)} />}
      {!emails.data ? <Loading error={emails.error} retry={emails.refetch} /> : emails.data.length === 0 ? (
        <p className="rounded-lg border border-line bg-surface p-5 text-muted">
          {status === "waiting" ? "No emails are waiting for you." : "No emails sent yet."}
        </p>
      ) : (
        <ul className="space-y-4">{emails.data.map((e) => <EmailCard key={e.id} email={e} />)}</ul>
      )}
      <Rules />
    </div>
  );
}

function Compose({ close, customer }: { close: () => void; customer?: CustomerItem }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [chosen, setChosen] = useState<CustomerItem | null>(customer ?? null);
  const create = useMutation({
    mutationFn: (body: object) => api.post<CustomerEmail>("/emails", body),
    onSuccess: () => { void refresh(); close(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const send = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "send";
    const to = String(form.get("to_email") ?? "").trim();
    create.mutate({
      subject: String(form.get("subject")), body: String(form.get("body")),
      to_email: to || null, customer_id: chosen?.id ?? null, send,
    });
  };
  return (
    <form onSubmit={submit} className="rounded-lg border border-line bg-surface p-5">
      <h2 className="mb-4 font-medium">Write an email</h2>
      <CustomerPicker chosen={chosen} choose={setChosen} />
      <Field label={chosen ? "To (optional)" : "To"} name="to_email" type="email" required={!chosen} maxLength={254}
        autoComplete="off" hint={chosen ? "Left empty: the customer’s own email address" : undefined} />
      <Field label="Subject" name="subject" maxLength={200} autoComplete="off" />
      <TextArea label="Message" name="body" rows={8} maxLength={10000} required />
      <FormError error={create.error} />
      <div className="flex flex-wrap gap-3">
        <button type="submit" value="send" disabled={create.isPending} className={button}>Send now</button>
        <button type="submit" value="draft" disabled={create.isPending} className={quiet}>Save as draft</button>
        <button type="button" onClick={close} className={textButton}>Cancel</button>
      </div>
    </form>
  );
}

function EmailCard({ email }: { email: CustomerEmail }) {
  const { api } = useBusiness();
  const refresh = useRefresh();
  const [editing, setEditing] = useState(false);
  const act = useMutation({
    mutationFn: (path: "send" | "discard") => api.post<CustomerEmail>(`/emails/${email.id}/${path}`, {}),
    onSuccess: () => { void refresh(); },
  });
  const save = useMutation({
    mutationFn: (body: object) => api.patch<CustomerEmail>(`/emails/${email.id}`, body),
    onSuccess: () => { setEditing(false); void refresh(); },
  });
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    save.mutate({ to_email: String(form.get("to_email")), subject: String(form.get("subject")), body: String(form.get("body")) });
  };
  const draft = email.status === "draft";
  return (
    <li className="rounded-lg border border-line bg-surface p-5">
      <p className="flex flex-wrap gap-x-3 text-sm text-muted">
        <span>{kinds[email.category]}</span>
        {email.customer_id && <Link to={`/customers/${email.customer_id}`} className="text-accent underline">{email.customer_name ?? "Customer"}</Link>}
        {email.call_id && <Link to={`/calls/${email.call_id}`} className="text-accent underline">The call</Link>}
        <span>{sentLine(email)}</span>
      </p>
      {email.held_reason && <p className="mt-2 text-sm font-medium text-warn">{email.held_reason}</p>}
      {email.category === "assistant" && draft && (
        <p className="mt-2 text-sm font-medium text-warn">Your assistant wrote this. Check every detail before sending.</p>
      )}
      {editing ? (
        <form onSubmit={submit} className="mt-3">
          <Field label="To" name="to_email" type="email" maxLength={254} defaultValue={email.to_email} autoComplete="off" />
          <Field label="Subject" name="subject" maxLength={200} defaultValue={email.subject} autoComplete="off" />
          <TextArea label="Message" name="body" rows={8} maxLength={10000} required defaultValue={email.body} />
          <FormError error={save.error} />
          <div className="flex flex-wrap gap-3">
            <button type="submit" className={quiet} disabled={save.isPending}>Save</button>
            <button type="button" className={textButton} onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </form>
      ) : (
        <>
          <p className="mt-2 break-words text-sm">
            To {email.to_email}
            {email.address_from_caller && <span className="text-warn"> (heard on the call: check the spelling)</span>}
          </p>
          <h3 className="mt-1 break-words font-medium">{email.subject}</h3>
          <p className="mt-2 whitespace-pre-wrap break-words">{email.body}</p>
          {draft && (
            <div className="mt-4 flex flex-wrap gap-3">
              <button type="button" className={button} disabled={act.isPending} onClick={() => act.mutate("send")}>Send</button>
              <button type="button" className={quiet} onClick={() => setEditing(true)}>Edit</button>
              <button type="button" className={textButton} disabled={act.isPending}
                onClick={() => { if (window.confirm("Discard this email? It won’t be sent.")) act.mutate("discard"); }}>Discard</button>
            </div>
          )}
          <FormError error={act.error} />
        </>
      )}
    </li>
  );
}

function sentLine(email: CustomerEmail) {
  if (email.status === "draft") return <>Made <time dateTime={email.created_at}>{when.format(new Date(email.created_at))}</time></>;
  if (email.status === "discarded") return "Discarded";
  const how = email.sent_by_rule ? "by your rule" : "by you";
  if (email.status === "queued") return `Sending ${how}…`;
  const at = email.sent_at ?? email.created_at;
  return <>Sent {how}, <time dateTime={at}>{when.format(new Date(at))}</time></>;
}

export function Rules() {
  const { api, key, business } = useBusiness();
  const queryClient = useQueryClient();
  const rules = useQuery({ queryKey: [...key, "emails", "rules"], queryFn: () => api.get<EmailRules>("/emails/rules") });
  const [saved, setSaved] = useState<Rule | null>(null);
  const save = useMutation({
    mutationFn: (change: { category: Rule; mode: Mode }) => api.put<EmailRules>("/emails/rules", change),
    onSuccess: (data, change) => { queryClient.setQueryData([...key, "emails", "rules"], data); setSaved(change.category); },
  });
  const owner = business.role === "owner";
  return (
    <section aria-labelledby="email-rules" className="rounded-lg border border-line bg-surface p-5">
      <h2 id="email-rules" className="mb-2 text-lg font-medium">Emails about appointments</h2>
      <p className="mb-4 text-sm text-muted">
        Written from your calendar, to customers who have an email address. Your assistant’s own drafts always wait for you.
        If more than 20 would go out automatically in an hour, the rest wait here for you.
      </p>
      {!rules.data ? <Loading error={rules.error} retry={rules.refetch} /> : (
        (Object.keys(ruleLabels) as Rule[]).map((rule) => owner ? (
          <Select key={rule} label={ruleLabels[rule]} value={rules.data[rule]} options={modes} disabled={save.isPending}
            onChange={(e) => { setSaved(null); save.mutate({ category: rule, mode: e.target.value as Mode }); }} />
        ) : (
          <p key={rule} className="mb-2">{ruleLabels[rule]}: <span className="font-medium">{modes.find((m) => m.value === rules.data[rule])?.label}</span></p>
        ))
      )}
      {!owner && <p className="text-sm text-muted">Only an owner can change these.</p>}
      <div role="status">{saved && <p className="text-sm text-good">Saved</p>}</div>
      <FormError error={save.error} />
    </section>
  );
}
