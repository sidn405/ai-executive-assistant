import { useState } from "react";
import { Checkbox, Field, Select, TextArea } from "../../components/Form";
import { ItemList } from "../../components/ItemList";
import type { Service } from "../../services/api";
import { formatPrice, parsePrice } from "../../services/money";

const priceTypes: { value: Service["price_type"]; label: string }[] = [
  { value: "fixed", label: "Fixed price" },
  { value: "starting_at", label: "Starting at" },
  { value: "hourly", label: "Per hour" },
  { value: "quote_only", label: "Quote only, no price given" },
];

function ServiceFields({ service }: { service: Service | null }) {
  const [priceType, setPriceType] = useState<string>(service?.price_type ?? "fixed");
  const priced = priceType !== "quote_only";
  return (
    <>
      <Field label="Service" name="name" maxLength={200} defaultValue={service?.name} />
      <TextArea label="Description" name="description" defaultValue={service?.description ?? ""} />
      <div className="grid gap-x-4 sm:grid-cols-2">
        <Select label="Pricing" name="price_type" value={priceType} onChange={(e) => setPriceType(e.target.value)} options={priceTypes} />
        {priced && (
          <Field label="Price in US dollars" name="price" inputMode="decimal"
            defaultValue={service?.price_minor != null ? (service.price_minor / 100).toFixed(2) : ""} />
        )}
      </div>
      <Field label="Usual length in minutes" name="duration_minutes" type="number" min={1} max={10080} required={false}
        defaultValue={service?.duration_minutes ?? ""} />
      {priced && <Checkbox label="The assistant can tell customers this price" name="is_quotable" defaultChecked={service?.is_quotable ?? true} />}
      <Checkbox label="We offer this service" name="active" defaultChecked={service?.active ?? true} />
    </>
  );
}

function read(form: FormData) {
  const price_type = String(form.get("price_type")) as Service["price_type"];
  const priced = price_type !== "quote_only";
  const price = priced ? parsePrice(String(form.get("price"))) : null;
  if (price === undefined) return "Enter a price such as 120 or 120.50, or choose quote only.";
  const minutes = String(form.get("duration_minutes"));
  return {
    name: String(form.get("name")),
    description: String(form.get("description")),
    price_type,
    price_minor: price,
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
          {service.duration_minutes && ` · ${service.duration_minutes} min`}
        </>
      )}
      fields={(service) => <ServiceFields service={service} />}
      read={read}
    />
  );
}
