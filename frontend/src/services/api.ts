import type { components } from "../types/api";

export type Account = components["schemas"]["Account"];
export type SessionInfo = components["schemas"]["SessionInfo"];
export type DevMessage = components["schemas"]["DevMessage"];
export type BusinessSummary = components["schemas"]["BusinessSummary"];
export type Template = components["schemas"]["Template"];
export type Profile = components["schemas"]["Profile"];
export type ProfileChanges = components["schemas"]["ProfileChanges"];
export type Service = components["schemas"]["Service"];
export type Assistant = components["schemas"]["Assistant"];
export type AssistantChanges = components["schemas"]["AssistantChanges"];
export type Permission = components["schemas"]["Permission"];
export type Faq = components["schemas"]["Faq"];

export class ApiError extends Error {
  constructor(readonly status: number, readonly code: string, message: string) { super(message); }
}

/** Says which field is wrong. The first problem is enough to act on. */
function validationMessage(errors: { field: (string | number)[]; message: string }[]) {
  const [first] = errors;
  if (!first) return "Some fields are invalid.";
  if (first.field.includes("email")) return "Enter a valid email address.";
  const field = first.field.filter((part) => typeof part === "string" && part !== "body").at(-1);
  const message = first.message.replace("Value error, ", "");
  const text = field ? `${String(field).replaceAll("_", " ")}: ${message}` : message;
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`;
}

async function request<T>(method: string, path: string, body?: unknown, businessId?: string): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      method,
      // The server refuses changes without this header, which other websites cannot send.
      headers: {
        "X-Requested-With": "vea",
        ...(body !== undefined && { "Content-Type": "application/json" }),
        ...(businessId && { "X-Tenant-Id": businessId }),
      },
      ...(body !== undefined && { body: JSON.stringify(body) }),
    });
  } catch {
    throw new ApiError(0, "unreachable", "Can’t reach the server. Check your connection and try again.");
  }
  if (response.status === 204) return undefined as T;
  const isJson = /json/.test(response.headers.get("content-type") ?? "");
  const data: unknown = isJson ? await response.json() : null;
  if (response.ok && isJson) return data as T;
  const problem = data as { code?: string; detail?: string; errors?: { field: (string | number)[]; message: string }[] } | null;
  if (problem?.code === "validation_failed") {
    throw new ApiError(response.status, problem.code, validationMessage(problem.errors ?? []));
  }
  throw new ApiError(
    response.status,
    problem?.code ?? "unknown",
    problem?.detail ?? "The server isn’t answering properly. Try again shortly.",
  );
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T = undefined>(path: string, body?: unknown) => request<T>("POST", path, body),
  delete: (path: string) => request<undefined>("DELETE", path),
};

/** Calls about one business. The server checks that the signed-in person belongs to it. */
export function businessApi(id: string) {
  return {
    get: <T>(path: string) => request<T>("GET", path, undefined, id),
    post: <T>(path: string, body: unknown) => request<T>("POST", path, body, id),
    put: <T>(path: string, body: unknown) => request<T>("PUT", path, body, id),
    patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body, id),
    delete: (path: string) => request<undefined>("DELETE", path, undefined, id),
  };
}
