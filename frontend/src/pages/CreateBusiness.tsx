import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { Field, FormError, Select, SubmitButton, textButton } from "../components/Form";
import { Loading } from "../components/Status";
import { accountKey } from "../hooks/useAccount";
import { useSelectBusiness } from "../hooks/useBusiness";
import { useSignOut } from "../hooks/useSignOut";
import { api, type Template } from "../services/api";
import { localTimezone, timezoneOptions } from "../services/timezones";

export function CreateBusiness() {
  const { businesses, select } = useSelectBusiness();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [industry, setIndustry] = useState("general");
  const [timezone, setTimezone] = useState(localTimezone);
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api.get<Template[]>("/industry-templates") });
  const signOut = useSignOut();
  const create = useMutation({
    mutationFn: (name: string) =>
      api.post<{ id: string }>("/tenants", { name, industry_key: industry, timezone }),
    onSuccess: async ({ id }) => {
      await queryClient.invalidateQueries({ queryKey: accountKey });
      select(id);
      await navigate("/settings/business");
    },
  });

  if (!templates.data) return <Loading error={templates.error} retry={templates.refetch} />;
  const template = templates.data.find((t) => t.key === industry);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    create.mutate(String(new FormData(event.currentTarget).get("name")));
  }

  return (
    <form onSubmit={submit}>
      <h1 className="mb-2 text-xl font-semibold">{businesses.length ? "Add a business" : "Set up your business"}</h1>
      <p className="mb-6 text-muted">You can change all of this later.</p>
      <FormError error={create.error ?? signOut.error} />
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
        </div>
      )}
      <Select label="Time zone" value={timezone} onChange={(event) => setTimezone(event.target.value)} options={timezoneOptions(timezone)} />
      <SubmitButton pending={create.isPending}>Create business</SubmitButton>
      <div className="mt-4">
        {businesses.length > 0
          ? <Link to="/settings" className={`${textButton} inline-flex items-center`}>Cancel</Link>
          : <button type="button" onClick={() => signOut.mutate()} className={textButton}>Sign out</button>}
      </div>
    </form>
  );
}
