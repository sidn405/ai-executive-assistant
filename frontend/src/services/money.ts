import type { Service } from "./api";

/** Reads a typed price as cents without floating point. Undefined means it isn't a price. */
export function parsePrice(text: string): number | undefined {
  const match = /^\$?(\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.(\d{1,2}))?$/.exec(text.trim());
  if (!match?.[1]) return undefined;
  return Number(match[1].replaceAll(",", "") + (match[2] ?? "").padEnd(2, "0"));
}

export function formatPrice({ price_type, price_minor, currency }: Pick<Service, "price_type" | "price_minor" | "currency">) {
  if (price_type === "quote_only" || price_minor === null) return "Quote only";
  const amount = new Intl.NumberFormat("en-US", { style: "currency", currency }).format(price_minor / 100);
  return { fixed: amount, starting_at: `From ${amount}`, hourly: `${amount} per hour` }[price_type];
}
