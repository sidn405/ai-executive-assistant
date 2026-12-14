import type { components } from "../types/api";

export type Readiness = components["schemas"]["Ready"];

export async function fetchReadiness(): Promise<Readiness> {
  const response = await fetch("/api/v1/health/ready");
  const type = response.headers.get("content-type") ?? "";
  // 503 is a valid answer here: it carries the status of each dependency.
  if ((response.ok || response.status === 503) && type.startsWith("application/json")) {
    return (await response.json()) as Readiness;
  }
  throw new Error("The API did not answer.");
}
