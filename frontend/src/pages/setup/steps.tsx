import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Field, FormError, SaveBar, Select, TextArea } from "../../components/Form";
import { Loading } from "../../components/Status";
import { VoiceSamples } from "../../components/VoiceSamples";
import { useAccount } from "../../hooks/useAccount";
import { useBusiness, useProfile } from "../../hooks/useBusiness";
import { api as site, type Assistant, type AssistantChanges, type PhoneNumber, type Subscription, type Template } from "../../services/api";
import { timezoneOptions } from "../../services/timezones";
import { personalities } from "../assistant/AssistantSettings";
import { readable } from "../calls/NumberPicker";

const link = "font-medium text-accent underline";
const main = "inline-flex min-h-11 items-center rounded-md bg-accent px-5 font-medium text-surface hover:bg-accent-strong";
const read = (event: FormEvent<HTMLFormElement>) => {
  event.preventDefault();
  const form = new FormData(event.currentTarget);
  return (name: string) => String(form.get(name) ?? "");
};

export function Account() {
  const { data } = useAccount();
  return <p>You’re signed in as <span className="font-medium break-all">{data?.email}</span>. Change your address or password under <Link to="/settings" className={link}>Settings</Link>.</p>;
}

/** The few details an assistant can't do without. The rest are under Settings. */
export function BusinessForm() {
  const { profile, save } = useProfile();
  const [unreachable, setUnreachable] = useState(false);
  if (!profile.data) return <Loading error={profile.error} retry={profile.refetch} />;
  const data = profile.data;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    const value = read(event);
    const reachable = Boolean(value("phone").trim() || value("email").trim());
    setUnreachable(!reachable);
    if (reachable) save.mutate({
      version: data.version, display_name: value("display_name"), description: value("description"), phone: value("phone"), email: value("email"),
      service_areas: value("service_areas").split("\n").map((area) => area.trim()).filter(Boolean), timezone: value("timezone"),
    });
  };
  return (
    <form key={data.version} onSubmit={submit} onChange={() => { if (save.isSuccess) save.reset(); }}>
      <Field label="Business name" name="display_name" maxLength={200} defaultValue={data.display_name} />
      <TextArea label="What the business does" name="description" required defaultValue={data.description ?? ""} hint="A sentence or two, as you’d tell a new customer" />
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label="Phone" name="phone" type="tel" required={false} maxLength={200} defaultValue={data.phone ?? ""} />
        <Field label="Email" name="email" type="email" required={false} maxLength={200} defaultValue={data.email ?? ""} />
      </div>
      <p className="-mt-2 mb-4 text-sm text-muted">Give at least one. Your assistant tells callers how to reach you, and customers’ replies to emails go to your email address.</p>
      <TextArea label="Areas served (optional)" name="service_areas" defaultValue={data.service_areas.join("\n")} hint="One per line" />
      <Select label="Time zone" name="timezone" defaultValue={data.timezone} options={timezoneOptions(data.timezone)} />
      <p className="text-sm text-muted">Your address, website and policies are under <Link to="/settings/business" className={link}>Business details</Link>.</p>
      <FormError error={unreachable ? new Error("Give a phone number or an email address.") : save.error} />
      <SaveBar pending={save.isPending} saved={save.isSuccess} />
    </form>
  );
}

export function Industry() {
  const { profile, save } = useProfile();
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => site.get<Template[]>("/industry-templates") });
  if (!profile.data || !templates.data) return <Loading error={profile.error ?? templates.error} retry={profile.error ? profile.refetch : templates.refetch} />;
  const { version, industry_key } = profile.data;
  const options = templates.data.map((t) => ({ value: t.key, label: t.name }));
  return (
    <form key={version} onSubmit={(event) => save.mutate({ version, industry_key: read(event)("industry") || null })}>
      <Select label="Industry" name="industry" defaultValue={industry_key ?? ""} options={industry_key ? options : [{ value: "", label: "Not chosen" }, ...options]} />
      <p className="text-sm text-muted">You chose this when you created the business, and got its suggested services and questions. Changing it here keeps those.</p>
      <FormError error={save.error} />
      <SaveBar pending={save.isPending} saved={save.isSuccess} />
    </form>
  );
}

/** Saving is what finishes the step, whether or not anything was changed. */
function useAssistant(done: () => void) {
  const { api, key } = useBusiness();
  const client = useQueryClient();
  const queryKey = [...key, "assistant"];
  const assistant = useQuery({ queryKey, queryFn: () => api.get<Assistant>("/assistant"), refetchOnWindowFocus: false, refetchOnReconnect: false });
  const save = useMutation({
    mutationFn: (changes: AssistantChanges) => api.patch<Assistant>("/assistant", changes),
    onSuccess: (saved) => { client.setQueryData(queryKey, saved); done(); },
  });
  return { assistant, save };
}

export function AssistantForm({ done }: { done: () => void }) {
  const { assistant, save } = useAssistant(done);
  if (!assistant.data) return <Loading error={assistant.error} retry={assistant.refetch} />;
  const data = assistant.data;
  const submit = (event: FormEvent<HTMLFormElement>) => {
    const value = read(event);
    save.mutate({ version: data.version, name: value("name"), personality: value("personality") as Assistant["personality"], greeting: value("greeting") });
  };
  return (
    <form key={data.version} onSubmit={submit}>
      <Field label="Assistant’s name" name="name" maxLength={50} defaultValue={data.name} />
      <Select label="Personality" name="personality" defaultValue={data.personality} options={personalities} />
      <TextArea label="Greeting" name="greeting" maxLength={500} defaultValue={data.greeting ?? ""}
        hint="{business} and {assistant} are replaced with the names. It always says that this is an AI." />
      <figure className="mb-4 rounded-lg border border-line p-4">
        <figcaption className="mb-1 text-sm text-muted">What customers hear first, as last saved</figcaption>
        <blockquote className="break-words whitespace-pre-line">{data.opening}</blockquote>
      </figure>
      <FormError error={save.error} />
      <SaveBar pending={save.isPending} saved={false}>Save and continue</SaveBar>
    </form>
  );
}

export function VoiceForm({ done }: { done: () => void }) {
  const { assistant, save } = useAssistant(done);
  if (!assistant.data) return <Loading error={assistant.error} retry={assistant.refetch} />;
  const data = assistant.data;
  const submit = (event: FormEvent<HTMLFormElement>) => save.mutate({ version: data.version, voice_gender: read(event)("voice_gender") as Assistant["voice_gender"] });
  return (
    <form key={data.version} onSubmit={submit}>
      <Select label="Voice" name="voice_gender" defaultValue={data.voice_gender} options={[{ value: "female", label: "Female" }, { value: "male", label: "Male" }]} />
      <VoiceSamples />
      <p className="text-sm text-muted">These are for calls in English. For Spanish, see <Link to="/assistant" className={link}>My AI Assistant</Link>.</p>
      <FormError error={save.error} />
      <SaveBar pending={save.isPending} saved={false}>Save and continue</SaveBar>
    </form>
  );
}

export function Plan() {
  const { api, key } = useBusiness();
  const found = useQuery({ queryKey: [...key, "subscription"], queryFn: () => api.get<Subscription>("/subscription") });
  if (!found.data) return <Loading error={found.error} retry={found.refetch} />;
  const { plan, standing } = found.data;
  const works = standing === "ok" || standing === "past_due";
  if (plan && works) return <p>You’re on the <span className="font-medium">{plan.name}</span> plan{plan.call_minutes > 0 ? `, with ${plan.call_minutes} call minutes a month` : ", which has no phone answering"}. <Link to="/billing" className={link}>See or change it</Link></p>;
  if (works) return <p>This business doesn’t need a plan at the moment. <Link to="/billing" className={link}>See the plans</Link></p>;
  return (
    <>
      <p className="mb-4">Your assistant starts working once you have a plan. For it to answer your phone, choose one with call minutes. Afterwards, press “Continue setting up” at the top of the page.</p>
      <Link to="/billing" className={main}>See the plans</Link>
    </>
  );
}

function useNumbers() {
  const { api, key } = useBusiness();
  return useQuery({ queryKey: [...key, "phone-numbers"], queryFn: () => api.get<PhoneNumber[]>("/phone-numbers") });
}

export function NumberReady() {
  const numbers = useNumbers();
  if (!numbers.data) return <Loading error={numbers.error} retry={numbers.refetch} />;
  return (
    <>
      <p className="mb-3">Your assistant answers <span className="font-medium tabular-nums">{numbers.data.map((n) => readable(n.e164)).join(", ")}</span>.</p>
      <p>To keep the number your customers already call, <Link to="/receptionist" className={link}>forward it to this one</Link>.</p>
    </>
  );
}

export function TestCall({ made }: { made: boolean }) {
  const numbers = useNumbers();
  const [first] = numbers.data ?? [];
  if (!numbers.data) return <Loading error={numbers.error} retry={numbers.refetch} />;
  if (!first) return <p>First get a phone number, in the step above. Until then you can <Link to="/assistant/chat" className={link}>try a conversation</Link> by typing.</p>;
  if (made) return <p role="status">Your assistant has answered a call. Read what was said in <Link to="/calls" className={link}>Call History</Link>.</p>;
  return (
    <>
      <p className="mb-3">From your own phone, call <a href={`tel:${first.e164}`} className={`${link} tabular-nums`}>{readable(first.e164)}</a> and talk as a customer would. You could:</p>
      <ul className="mb-4 list-disc space-y-1 pl-5">
        <li>ask the price of something you offer</li>
        <li>ask when you’re open</li>
        <li>leave a message for yourself</li>
      </ul>
      <p role="status" className="text-sm text-muted">Waiting for your call. This changes by itself within a few seconds of it starting. The call uses your plan’s minutes.</p>
    </>
  );
}

/** Where customers' answers go: the one thing about email worth checking before any is sent. */
export function Replies() {
  const { profile } = useProfile();
  if (!profile.data) return <Loading error={profile.error} retry={profile.refetch} />;
  const { email } = profile.data;
  return (
    <p className="mb-4">
      Your assistant can send emails in your business’s name. It doesn’t read your inbox.{" "}
      {email ? <>Customers’ replies go to <span className="font-medium break-all">{email}</span>.</>
        : <span className="text-warn">Add your email under “Describe your business” first, so that customers’ replies reach you.</span>}
    </p>
  );
}
