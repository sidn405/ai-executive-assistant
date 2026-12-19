import { useQuery } from "@tanstack/react-query";
import type { FormEvent } from "react";
import { Link } from "react-router";
import { Checkbox, Field, FormError, SaveBar, Select, TextArea } from "../../components/Form";
import { Loading, ReadOnlyNote } from "../../components/Status";
import { useBusiness, useProfile } from "../../hooks/useBusiness";
import { api, type Template } from "../../services/api";
import { timezoneOptions } from "../../services/timezones";

const heading = "mt-8 mb-4 font-medium";

// Every half hour from 4:00 AM to noon, as the server accepts.
const briefingTimes = [
  { value: "", label: "Off" },
  ...Array.from({ length: 17 }, (_, i) => {
    const hour = 4 + Math.floor(i / 2);
    const minute = i % 2 ? "30" : "00";
    return { value: `${String(hour).padStart(2, "0")}:${minute}:00`, label: `${hour}:${minute} ${hour < 12 ? "AM" : "PM"}` };
  }),
];

export function BusinessDetails() {
  const { canEdit } = useBusiness();
  const { profile, save } = useProfile();
  const templates = useQuery({ queryKey: ["templates"], queryFn: () => api.get<Template[]>("/industry-templates") });
  if (!profile.data || !templates.data) {
    return <Loading error={profile.error ?? templates.error} retry={profile.error ? profile.refetch : templates.refetch} />;
  }
  const data = profile.data;

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const value = (name: string) => String(form.get(name) ?? "");
    save.mutate({
      version: data.version,
      display_name: value("display_name"),
      legal_name: value("legal_name"),
      industry_key: value("industry_key") || null,
      description: value("description"),
      phone: value("phone"),
      email: value("email"),
      website: value("website"),
      address: {
        street: value("street"), unit: value("unit"), city: value("city"),
        region: value("region"), postal_code: value("postal_code"), country: value("country"),
      },
      timezone: value("timezone"),
      service_areas: value("service_areas").split("\n").map((area) => area.trim()).filter(Boolean),
      policies: {
        appointments: value("appointments"), cancellation: value("cancellation"),
        refund: value("refund"), payment: value("payment"),
      },
      emergency_procedure: value("emergency_procedure"),
      call_transcript_days: Number(value("call_transcript_days")),
      email_silent_calls: form.has("email_silent_calls"),
      briefing_at: value("briefing_at") || null,
    });
  }

  const optional = { required: false, maxLength: 200 };
  const { address, policies } = data;
  const industries = templates.data.map((t) => ({ value: t.key, label: t.name }));
  return (
    // A new version rebuilds the form, showing values as the server stored them.
    <form key={data.version} onSubmit={submit} onChange={() => { if (save.isSuccess) save.reset(); }}>
      {!canEdit && <ReadOnlyNote />}
      <fieldset disabled={!canEdit}>
        <h2 className="mb-4 font-medium">Morning briefing</h2>
        <Select label="Email the owners a briefing at" name="briefing_at" defaultValue={data.briefing_at ?? ""} options={briefingTimes} />
        <p className="-mt-2 mb-4 text-sm text-muted">
          Today’s appointments and tasks, the last day’s calls, and what’s waiting for your decision. Sent every day, in your
          business’s time zone.
        </p>

        <h2 className={heading}>About the business</h2>
        <p className="-mt-3 mb-4 text-muted">
          Looking for prices? They’re in the Knowledge Base, under{" "}
          <Link to="/knowledge" className="font-medium text-accent underline">Services and prices</Link>.
        </p>
        <Field label="Business name" name="display_name" maxLength={200} defaultValue={data.display_name} />
        <Field label="Legal name" name="legal_name" {...optional} defaultValue={data.legal_name ?? ""} hint="If different from the business name" />
        <Select label="Industry" name="industry_key" defaultValue={data.industry_key ?? ""}
          options={data.industry_key ? industries : [{ value: "", label: "Not chosen" }, ...industries]} />
        <TextArea label="What the business does" name="description" defaultValue={data.description ?? ""} />
        <TextArea label="Areas served" name="service_areas" defaultValue={data.service_areas.join("\n")} hint="One per line" />
        <Select label="Time zone" name="timezone" defaultValue={data.timezone} options={timezoneOptions(data.timezone)} />

        <h2 className={heading}>Contact</h2>
        <Field label="Phone" name="phone" type="tel" {...optional} defaultValue={data.phone ?? ""} />
        <Field label="Email" name="email" type="email" {...optional} defaultValue={data.email ?? ""} />
        <Field label="Website" name="website" {...optional} defaultValue={data.website ?? ""} />
        <div className="grid gap-x-4 sm:grid-cols-2">
          <Field label="Street address" name="street" {...optional} defaultValue={address.street ?? ""} />
          <Field label="Suite or unit" name="unit" {...optional} defaultValue={address.unit ?? ""} />
          <Field label="City" name="city" {...optional} defaultValue={address.city ?? ""} />
          <Field label="State or region" name="region" {...optional} defaultValue={address.region ?? ""} />
          <Field label="Postal code" name="postal_code" {...optional} defaultValue={address.postal_code ?? ""} />
          <Field label="Country" name="country" {...optional} defaultValue={address.country ?? ""} />
        </div>

        <h2 className={heading}>Policies</h2>
        <p className="-mt-3 mb-4 text-sm text-muted">Leave one blank and the assistant will say it needs to check with you.</p>
        <TextArea label="Appointments" name="appointments" defaultValue={policies.appointments ?? ""} />
        <TextArea label="Cancellations" name="cancellation" defaultValue={policies.cancellation ?? ""} />
        <TextArea label="Refunds" name="refund" defaultValue={policies.refund ?? ""} />
        <TextArea label="Payment" name="payment" defaultValue={policies.payment ?? ""} />
        <TextArea label="Emergencies" name="emergency_procedure" defaultValue={data.emergency_procedure ?? ""}
          hint="What a customer with an urgent problem should do" />

        <h2 className={heading}>Calls</h2>
        <Field label="Keep what callers said for (days)" name="call_transcript_days" type="number" min={1} max={365}
          inputMode="numeric" defaultValue={data.call_transcript_days}
          hint="Then it’s erased. The record of the call, its summary and any message for you stay. From 1 to 365 days." />
        <Checkbox label="Email me about calls where the caller said nothing" name="email_silent_calls"
          defaultChecked={data.email_silent_calls} />
        <p className="-mt-2 mb-4 text-sm text-muted">Hang-ups and silent calls are always in Call history.</p>
      </fieldset>
      <FormError error={save.error} />
      {canEdit && <SaveBar pending={save.isPending} saved={save.isSuccess} />}
    </form>
  );
}
