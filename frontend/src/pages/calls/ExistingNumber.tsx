import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, SaveBar } from "../../components/Form";
import { Loading } from "../../components/Status";
import { useBusiness } from "../../hooks/useBusiness";
import type { AnsweringChanges, AnsweringRules, CallItem } from "../../services/api";

type Forwarding = AnsweringRules["forwarding"];

const link = "font-medium text-accent underline";
const when = new Intl.DateTimeFormat("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

/** What to dial: ten digits for a US or Canadian number, as carriers' codes expect, else the whole number. */
function dialled(e164: string) {
  return e164.startsWith("+1") && e164.length === 12 ? e164.slice(2) : e164;
}

/** The last ten digits, to compare numbers however they were typed. The server makes the real check. */
function same(a: string | null | undefined, b: string | null | undefined) {
  const digits = (n: string | null | undefined) => (n ?? "").replace(/\D/g, "").slice(-10);
  return Boolean(a && b) && digits(a).length >= 7 && digits(a) === digits(b);
}

/** Keeping the business's own number, forwarded by its carrier to the assistant's number. */
export function ExistingNumber({ appNumber }: { appNumber: string | undefined }) {
  const { api, key } = useBusiness();
  const queryClient = useQueryClient();
  const queryKey = [...key, "answering-rules"];
  const rules = useQuery({ queryKey, queryFn: () => api.get<AnsweringRules>("/answering-rules") });
  const latest = useQuery({ queryKey: [...key, "calls", "latest"], queryFn: () => api.get<CallItem[]>("/calls") });
  const save = useMutation({
    mutationFn: (changes: AnsweringChanges) => api.patch<AnsweringRules>("/answering-rules", changes),
    onSuccess: (saved) => { queryClient.setQueryData(queryKey, saved); },
  });
  if (!appNumber) {
    return (
      <section aria-labelledby="existing-number">
        <h2 id="existing-number" className="mb-2 text-lg font-medium">Use your existing number</h2>
        <p className="text-muted">Once your assistant’s number is connected, you can forward the number your customers already call to it.</p>
      </section>
    );
  }
  if (!rules.data) return <Loading error={rules.error} retry={rules.refetch} />;
  return (
    <section aria-labelledby="existing-number">
      <h2 id="existing-number" className="mb-2 text-lg font-medium">Use your existing number</h2>
      <p className="mb-4">
        Keep the number your customers already call. Your phone company forwards its calls to your assistant’s number,{" "}
        <span className="font-medium">{appNumber}</span>, so nobody needs a new number. Callers still see and dial yours.
      </p>
      {/* A new version rebuilds the form, showing values as the server stored them. */}
      <Setup key={rules.data.version} rules={rules.data} appNumber={appNumber} pending={save.isPending} saved={save.isSuccess}
        error={save.error} onSave={(changes) => save.mutate(changes)} onChange={() => { if (save.isSuccess) save.reset(); }} />
      <h3 className="mt-6 mb-1 font-medium">Check it works</h3>
      <p className="text-sm">
        From another phone, call your number. Within a minute the call appears in <Link to="/calls" className={link}>Call History</Link>.
      </p>
      {latest.data && (
        <p className="mt-1 text-sm text-muted">
          {latest.data[0] ? `Latest call: ${when.format(new Date(latest.data[0].started_at))}.` : "No calls yet."}
        </p>
      )}
    </section>
  );
}

function Setup({ rules, appNumber, pending, saved, error, onSave, onChange }: {
  rules: AnsweringRules; appNumber: string; pending: boolean; saved: boolean; error: Error | null;
  onSave: (changes: AnsweringChanges) => void; onChange: () => void;
}) {
  const [forwarding, setForwarding] = useState<Forwarding>(rules.forwarding);
  const [own, setOwn] = useState(rules.own_number ?? "");
  const transfers = rules.transfer_when !== "never";
  const loops = transfers && same(own, rules.transfer_number);
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onSave({ version: rules.version, own_number: own.trim() || null, forwarding });
  };
  const choices: { value: Forwarding; label: string; hint: string }[] = [
    { value: "unanswered", label: "Only calls I don’t answer", hint: "Your phone rings first; your assistant picks up if you don’t, or if you’re busy." },
    { value: "all", label: "Every call", hint: "Your assistant answers everything. Your phone doesn’t ring." },
    { value: "none", label: "Not forwarded", hint: "Callers dial your assistant’s number directly." },
  ];
  return (
    <form onSubmit={submit} onChange={onChange}>
      <Field label="Your existing business number" name="own_number" type="tel" maxLength={30} required={forwarding !== "none"}
        value={own} onChange={(e) => setOwn(e.target.value)} hint="The number your customers call now" />
      <fieldset className="mb-4">
        <legend className="mb-1 text-sm font-medium">Send to your assistant</legend>
        {choices.map((c) => (
          <label key={c.value} className="flex min-h-11 items-start gap-2 py-1">
            <input type="radio" name="forwarding" value={c.value} checked={forwarding === c.value}
              onChange={() => setForwarding(c.value)} className="mt-1" />
            <span><span className="font-medium">{c.label}</span><span className="block text-sm text-muted">{c.hint}</span></span>
          </label>
        ))}
      </fieldset>
      {forwarding === "all" && loops && (
        <p role="alert" className="mb-4 text-sm text-bad">
          Calls are put through to this same number, so they would come straight back to your assistant. Under{" "}
          <Link to="/settings/calls" className={link}>Settings &gt; Calls</Link>, put callers through to another phone, or turn
          transfers off, then save this.
        </p>
      )}
      {forwarding === "unanswered" && loops && (
        <p role="status" className="mb-4 text-sm text-muted">
          Calls are put through to this same number. If you miss one, your phone company sends it back to your assistant and the
          caller hears it again. Putting callers through to another phone avoids that.
        </p>
      )}
      {forwarding !== "none" && <Steps forwarding={forwarding} appNumber={appNumber} />}
      <FormError error={error} />
      <SaveBar pending={pending} saved={saved} />
    </form>
  );
}

function Steps({ forwarding, appNumber }: { forwarding: Exclude<Forwarding, "none">; appNumber: string }) {
  const n = dialled(appNumber);
  const all = forwarding === "all";
  const code = (text: string) => <code className="select-all rounded bg-canvas px-1 font-medium text-ink">{text}</code>;
  return (
    <div className="mb-4 rounded-lg border border-line bg-surface p-4">
      <h3 className="mb-2 font-medium">Turn on forwarding with your phone company</h3>
      <ul className="list-disc space-y-2 pl-5 text-sm">
        <li>AT&amp;T or T-Mobile mobile: dial {code(all ? `**21*${n}#` : `**004*${n}#`)} and press call. To stop, dial {code(all ? "##21#" : "##004#")}.</li>
        <li>Verizon mobile: dial {code(all ? `*72${n}` : `*71${n}`)} and press call. To stop, dial {code("*73")}.</li>
        <li>
          Landline, internet phone or business line: in your provider’s account or app, turn on{" "}
          {all ? "“forward all calls”" : "“forward when busy or no answer”"} to {code(appNumber)}.
        </li>
      </ul>
      <p className="mt-3 text-sm text-muted">
        Codes differ between phone companies and plans. If one doesn’t work, your phone company’s help pages have the right one.
        {!all && " Your phone usually rings for about 20 to 30 seconds first; some phone companies let you shorten that."}
      </p>
    </div>
  );
}
