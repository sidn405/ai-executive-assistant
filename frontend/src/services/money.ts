import type { Service } from "./api";

/** Reads a typed price as cents without floating point. Undefined means it isn't a price. */
export function parsePrice(text: string): number | undefined {
  const match = /^\$?(\d{1,3}(?:,\d{3})+|\d{1,7})(?:\.(\d{1,2}))?$/.exec(text.trim());
  if (!match?.[1]) return undefined;
  return Number(match[1].replaceAll(",", "") + (match[2] ?? "").padEnd(2, "0"));
}

/** An amount in US cents, such as an estimate. */
export const formatCents = (cents: number) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(cents / 100);

/** An amount in cents of any currency, such as a quote's total. */
export const formatMoney = (cents: number, currency: string) =>
  new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100);

/** A running cost. Never rounds a real cost down to nothing. */
export function formatCost(micros: number) {
  if (micros > 0 && micros < 10_000) return "Under $0.01";
  return new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(micros / 1_000_000);
}

export function formatPrice({ price_type, price_minor, currency }: Pick<Service, "price_type" | "price_minor" | "currency">) {
  if (price_type === "quote_only" || price_minor === null) return "Quote only";
  const amount = new Intl.NumberFormat("en-US", { style: "currency", currency }).format(price_minor / 100);
  return { fixed: amount, starting_at: `From ${amount}`, hourly: `${amount} per hour` }[price_type];
}
