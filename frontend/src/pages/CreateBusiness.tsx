import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Field, FormError, Select, SubmitButton, textButton } from "../components/Form";
import { Loading } from "../components/Status";
import { accountKey } from "../hooks/useAccount";
import { useSelectBusiness } from "../hooks/useBusiness";
import { useSignOut } from "../hooks/useSignOut";
import { api, type MayAdd, type Template } from "../services/api";
import { planNames } from "../services/planNames";
import { localTimezone, timezoneOptions } from "../services/timezones";

export function CreateBusiness() {
  const { businesses, select } = useSelectBusiness();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [industry, setIndustry] = useState("general");
  const [timezone, setTimezone] = useState(localTimezone);
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api.get<Template[]>("/industry-templates") });
  const mayAdd = useQuery({ queryKey: ["may-add-business"], queryFn: () => api.get<MayAdd>("/tenants/may-add"), staleTime: 0 });
  const signOut = useSignOut();
  async function open(id: string, page: string) {
    await queryClient.invalidateQueries({ queryKey: accountKey });
    select(id);
    await navigate(page);
  }
  const create = useMutation({
    mutationFn: (name: string) =>
      api.post<{ id: string }>("/tenants", { name, industry_key: industry, timezone }),
    onSuccess: ({ id }) => open(id, "/settings/business"),
  });
  const demo = useMutation({
    mutationFn: () => api.post<{ id: string }>("/tenants/demo"),
    onSuccess: ({ id }) => open(id, "/"),
  });
  const busy = create.isPending || demo.isPending;

  if (!templates.data) return <Loading error={templates.error} retry={templates.refetch} />;
  if (!mayAdd.data) return <Loading error={mayAdd.error} retry={mayAdd.refetch} />;
  const template = templates.data.find((t) => t.key === industry);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate(String(new FormData(event.currentTarget).get("name")));
  }

  if (!mayAdd.data.allowed) {
    return (
      <>
        <h1 className="mb-2 text-xl font-semibold">Add a business</h1>
        <p className="mb-6 text-muted">Adding another business comes with {planNames(mayAdd.data.plans)}, on any one of yours. The new business then chooses a plan of its own.</p>
        <FormError error={demo.error} />
        <Link to="/billing" className="flex min-h-11 items-center justify-center rounded-md bg-accent px-4 font-medium text-surface hover:bg-accent-strong">See plans</Link>
        {!businesses.some((b) => b.is_demo) && (
          <button type="button" disabled={busy} onClick={() => demo.mutate()} className={`${textButton} mt-4 block`}>Add the demo business</button>
        )}
        <Link to="/settings" className={`${textButton} mt-2 inline-flex items-center`}>Go back</Link>
      </>
    );
  }

  return (
    <form onSubmit={submit}>
      <h1 className="mb-2 text-xl font-semibold">{businesses.length ? "Add a business" : "Set up your business"}</h1>
      <p className="mb-6 text-muted">You can change all of this later.</p>
      <FormError error={create.error ?? demo.error ?? signOut.error} />
      <Field label="Business name" name="name" maxLength={200} autoComplete="organization" />
      <Select label="Starting point" value={industry} onChange={(event) => setIndustry(event.target.value)}
        options={templates.data.map((t) => ({ value: t.key, label: t.name }))} />
      {template && (
        <div className="mb-4 text-sm text-muted">
          <p>{template.summary}</p>
          <p className="mt-1">
            Adds {template.services.length > 0 && `${template.services.length} suggested services and `}
            {template.questions.length} common questions, all switched off until you review them.
          </p>
          {template.intake_questions.length > 0 && (
            <>
              <p className="mt-3">Your assistant asks callers these from the start. You can change them.</p>
              <ul className="mt-1 list-disc pl-5">
                {template.intake_questions.map((q) => <li key={q}>{q}</li>)}
              </ul>
            </>
          )}
          {template.emergency && <p className="mt-3">{template.emergency} You can change this too.</p>}
          {template.style && <p className="mt-3">Your assistant is told: “{template.style}” You can change this too.</p>}
          <p className="mt-3">
            The assistant may offer appointments up to {template.booking_days_ahead} days ahead
            {template.buffer_minutes > 0 && `, with ${template.buffer_minutes} minutes kept free after each`}.
            Change this in the Calendar.
          </p>
        </div>
      )}
      <Select label="Time zone" value={timezone} onChange={(event) => setTimezone(event.target.value)} options={timezoneOptions(timezone)} />
      <SubmitButton pending={busy}>Create business</SubmitButton>
      {!businesses.some((b) => b.is_demo) && (
        <div className="mt-6 border-t border-line pt-4 text-sm text-muted">
          <p>Want to look around first? The demo is a made-up cleaning company with prices and answers filled in. It stays separate from your own business.</p>
          <button type="button" disabled={busy} onClick={() => demo.mutate()} className={textButton}>Add the demo business</button>
        </div>
      )}
      <div className="mt-4">
        {businesses.length > 0
          ? <Link to="/settings" className={`${textButton} inline-flex items-center`}>Cancel</Link>
          : <button type="button" onClick={() => signOut.mutate()} className={textButton}>Sign out</button>}
      </div>
    </form>
  );
}
