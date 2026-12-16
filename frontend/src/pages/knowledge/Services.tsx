import { useState } from "react";
import { Checkbox, Field, Select, TextArea, textButton } from "../../components/Form";
import { ItemList } from "../../components/ItemList";
import type { Service } from "../../services/api";
import { formatPrice, parsePrice } from "../../services/money";

const priceTypes: { value: Service["price_type"]; label: string }[] = [
  { value: "fixed", label: "Fixed price" },
  { value: "starting_at", label: "Starting at" },
  { value: "hourly", label: "Per hour" },
  { value: "per_unit", label: "Per unit, such as per sq ft or per room" },
  { value: "tiered", label: "By size, in price bands" },
  { value: "quote_only", label: "Quote only, no price given" },
];

const MAX_BANDS = 10;
const dollars = (cents: number | null | undefined) => (cents != null ? (cents / 100).toFixed(2) : "");

function ServiceFields({ service }: { service: Service | null }) {
  const [priceType, setPriceType] = useState<string>(service?.price_type ?? "fixed");
  const [bands, setBands] = useState(() => service?.price_tiers?.length ?? 2);
  const priced = priceType !== "quote_only";
  const sized = priceType === "per_unit" || priceType === "tiered";
  return (
    <>
      <Field label="Service" name="name" maxLength={200} defaultValue={service?.name} />
      <TextArea label="Description" name="description" defaultValue={service?.description ?? ""} />
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Select label="Pricing" name="price_type" value={priceType} onChange={(e) => setPriceType(e.target.value)} options={priceTypes} />
        {priced && priceType !== "tiered" && (
          <Field label={priceType === "per_unit" ? "Rate per unit in US dollars" : "Price in US dollars"} name="price" inputMode="decimal"
            defaultValue={dollars(service?.price_minor)} />
        )}
        {sized && (
          <Field label="What you count" name="unit_name" maxLength={40} defaultValue={service?.unit_name ?? ""}
            hint={priceType === "per_unit" ? "As in “per sq ft” or “per room”" : "As in “up to 1,000 sq ft”"} />
        )}
        {priceType === "per_unit" && (
          <Field label="Minimum charge in US dollars (optional)" name="minimum" inputMode="decimal" required={false}
            defaultValue={dollars(service?.minimum_minor)} />
        )}
      </div>
      {priceType === "tiered" && (
        <fieldset className="mb-4">
          <legend className="mb-1 text-sm font-medium">Price bands, smallest first</legend>
          <p className="mb-2 text-sm text-muted">The assistant uses the first band the job fits. A bigger job than the last band is left for you to price.</p>
          <ol className="space-y-2">
            {Array.from({ length: bands }, (_, n) => {
              const band = service?.price_tiers?.[n];
              return (
                <li key={n} className="grid grid-cols-2 gap-x-4">
                  <Field label={`Band ${n + 1}: up to`} name={`band-size-${n}`} type="number" min={1} max={99999} step={1}
                    defaultValue={band?.up_to ?? ""} />
                  <Field label="Price in US dollars" name={`band-price-${n}`} inputMode="decimal" defaultValue={dollars(band?.price_minor)} />
                </li>
              );
            })}
          </ol>
          <div className="flex gap-4">
            {bands < MAX_BANDS && <button type="button" className={textButton} onClick={() => setBands(bands + 1)}>Add a band</button>}
            {bands > 1 && <button type="button" className={textButton} onClick={() => setBands(bands - 1)}>Remove the last band</button>}
          </div>
        </fieldset>
      )}
      <Field label="Usual length in minutes" name="duration_minutes" type="number" min={1} max={10080} required={false}
        defaultValue={service?.duration_minutes ?? ""} hint="Needed for the assistant to offer appointment times" />
      {priced && <Checkbox label="The assistant can tell customers this price" name="is_quotable" defaultChecked={service?.is_quotable ?? true} />}
      <Checkbox label="We offer this service" name="active" defaultChecked={service?.active ?? true} />
    </>
  );
}

function readBands(form: FormData) {
  const bands = [];
  for (let n = 0; form.has(`band-size-${n}`); n++) {
    const price = parsePrice(String(form.get(`band-price-${n}`)));
    const size = Number(form.get(`band-size-${n}`));
    if (price === undefined || !Number.isInteger(size) || size < 1) return `Give band ${n + 1} a whole-number size and a price such as 225.`;
    bands.push({ up_to: size, price_minor: price });
  }
  return bands;
}

function read(form: FormData) {
  const price_type = String(form.get("price_type")) as Service["price_type"];
  const priced = price_type !== "quote_only";
  const sized = price_type === "per_unit" || price_type === "tiered";
  const price = priced && price_type !== "tiered" ? parsePrice(String(form.get("price"))) : null;
  if (price === undefined) return "Enter a price such as 120 or 120.50, or choose quote only.";
  const minimumText = String(form.get("minimum") ?? "").trim();
  const minimum = price_type === "per_unit" && minimumText ? parsePrice(minimumText) : null;
  if (minimum === undefined) return "Enter the minimum charge like 150, or leave it empty.";
  const bands = price_type === "tiered" ? readBands(form) : null;
  if (typeof bands === "string") return bands;
  const minutes = String(form.get("duration_minutes"));
  return {
    name: String(form.get("name")),
    description: String(form.get("description")),
    price_type,
    price_minor: price,
    unit_name: sized ? String(form.get("unit_name")) : null,
    minimum_minor: minimum,
    price_tiers: bands,
    duration_minutes: minutes ? Number(minutes) : null,
    ...(priced && { is_quotable: form.has("is_quotable") }),
    active: form.has("active"),
  };
}

export function Services() {
  return (
    <ItemList<Service>
      path="/services"
      noun="a service"
      intro="The only prices your assistant may give. For anything else, it will say it needs to check with you."
      name={(service) => service.name}
      summary={(service) => (
        <>
          {formatPrice(service)}
          {service.price_type !== "quote_only" && !service.is_quotable && " · kept private"}
          {service.duration_minutes ? ` · ${service.duration_minutes} min` : " · no length, so no appointment times"}
        </>
      )}
      fields={(service) => <ServiceFields service={service} />}
      read={read}
    />
  );
}
