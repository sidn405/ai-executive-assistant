import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent } from "react";
import { Link } from "react-router";
import { Checkbox, Field, FormError, SaveBar, Select, TextArea } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import { OwnerLine } from "./OwnerLine";
import type { AnsweringRules, AnsweringChanges, PhoneNumber } from "../../services/api";

const heading = "mt-8 mb-4 text-lg font-medium";

export function Calls() {
  const { business } = useBusiness();
  if (business.role !== "owner") {
    return <p className="text-muted">Only the owner can see and change how calls are handled.</p>;
  }
  return <><PhoneNumbers /><CallRules /><OwnerLine /></>;
}

function PhoneNumbers() {
  const { api, key, business } = useBusiness();
  const numbers = useQuery({ queryKey: [...key, "phone-numbers"], queryFn: () => api.get<PhoneNumber[]>("/phone-numbers") });
  if (!numbers.data) return <Loading error={numbers.error} retry={numbers.refetch} />;
  return (
    <section aria-label="Phone numbers" className="mb-8">
      <h2 className="mb-4 text-lg font-medium">Your number</h2>
      {numbers.data.length === 0 ? (
        <p className="text-muted">
          No number is connected yet, so calls can’t reach the assistant. The site’s operator connects one,
          using your business ID.
        </p>
      ) : (
        <ul className="space-y-1">
          {numbers.data.map((n) => (
            <li key={n.e164}><span className="font-medium">{n.e164}</span>{n.label && <span className="text-muted"> · {n.label}</span>}</li>
          ))}
        </ul>
      )}
      <p className="mt-2 text-sm text-muted">Business ID: <code className="select-all text-ink">{business.id}</code></p>
    </section>
  );
}

function CallRules() {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "answering-rules"];
  const rules = useQuery({ queryKey, queryFn: () => api.get<AnsweringRules>("/answering-rules") });
  const save = useMutation({
    mutationFn: (changes: AnsweringChanges) => api.patch<AnsweringRules>("/answering-rules", changes),
    onSuccess: (saved) => { queryClient.setQueryData(queryKey, saved); },
  });
  if (!rules.data) return <Loading error={rules.error} retry={rules.refetch} />;
  const data = rules.data;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: string) => String(form.get(name) ?? "");
    save.mutate({
      version: data.version,
      transfer_number: value("transfer_number"),
      transfer_when: value("transfer_when") as AnsweringRules["transfer_when"],
      after_hours: value("after_hours") as AnsweringRules["after_hours"],
      screen_spam: form.get("screen_spam") === "on",
      blocked_numbers: value("blocked_numbers").split("\n").map((n) => n.trim()).filter(Boolean),
    });
  }

  return (
    // A new version rebuilds the form, showing values as the server stored them.
    <form key={data.version} onSubmit={submit} onChange={() => { if (save.isSuccess) save.reset(); }}>
      <p className="mb-6 text-muted">
        Opening hours are under{" "}
        <Link to="/settings/hours" className="font-medium text-accent underline">Hours</Link>.
      </p>

      <h2 className={heading}>Putting callers through to you</h2>
      <Field label="Your phone number" name="transfer_number" type="tel" required={false} maxLength={30}
        defaultValue={data.transfer_number ?? ""}
        hint="The phone you answer, not your assistant’s number. If you don’t pick up within 20 seconds, the assistant takes a message." />
      <Select label="Put callers through" name="transfer_when" defaultValue={data.transfer_when} options={[
        { value: "never", label: "Never: always take a message" },
        { value: "emergency", label: "For an emergency, at any time" },
        { value: "open_hours", label: "When they ask for you, during opening hours" },
        { value: "always", label: "When they ask for you, at any time" },
      ]} />
      <p className="-mt-2 mb-4 text-sm text-muted">
        An emergency is when someone’s safety or serious damage to property is at risk, or anything you describe under
        Emergencies in{" "}
        <Link to="/settings/business" className="font-medium text-accent underline">Business details</Link>.
        The assistant judges from what the caller says, so it can get this wrong.
      </p>

      <h2 className={heading}>After hours</h2>
      <Select label="When you’re closed, the assistant" name="after_hours" defaultValue={data.after_hours} options={[
        { value: "answer", label: "Answers questions as usual" },
        { value: "message_only", label: "Says you’re closed and takes a message" },
      ]} />

      <h2 className={heading}>Unwanted calls</h2>
      <Checkbox label="End recorded messages and sales calls politely, without emailing me" name="screen_spam"
        defaultChecked={data.screen_spam} />
      <p className="-mt-2 mb-4 text-sm text-muted">They’re still recorded, so you can check them later. When unsure, the assistant takes a message.</p>
      <TextArea label="Blocked numbers" name="blocked_numbers" defaultValue={data.blocked_numbers.join("\n")}
        hint="One per line. These callers hear that the business can’t take their call." />

      <FormError error={save.error} />
      <SaveBar pending={save.isPending} saved={save.isSuccess} />
    </form>
  );
}
