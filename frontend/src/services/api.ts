import type { components } from "../types/api";

export type Account = components["schemas"]["Account"];
export type AdminBoard = components["schemas"]["Board"];
export type AdminBusiness = components["schemas"]["BusinessDetails"];
export type AdminLock = components["schemas"]["Lock"];
export type AdminLogEntry = components["schemas"]["LogEntry"];
export type MayAdd = components["schemas"]["MayAdd"];
export type Bill = components["schemas"]["Bill"];
export type InvoicePayments = components["schemas"]["InvoicePayments"];
export type OnlinePayments = components["schemas"]["OnlinePayments"];
export type Site = components["schemas"]["Site"];
export type LegalPage = components["schemas"]["LegalPage"];
export type SessionInfo = components["schemas"]["SessionInfo"];
export type TwoStep = components["schemas"]["TwoStep"];
export type TwoStepSetup = components["schemas"]["TwoStepSetup"];
export type RecoveryCodes = components["schemas"]["RecoveryCodes"];
export type Team = components["schemas"]["Team"];
export type InvitationOffer = components["schemas"]["Offer"];
export type DevMessage = components["schemas"]["DevMessage"];
export type BusinessSummary = components["schemas"]["BusinessSummary"];
export type Template = components["schemas"]["Template"];
export type Profile = components["schemas"]["Profile"];
export type ProfileChanges = components["schemas"]["ProfileChanges"];
export type Service = components["schemas"]["Service"];
export type Assistant = components["schemas"]["Assistant"];
export type AssistantChanges = components["schemas"]["AssistantChanges"];
export type Permission = components["schemas"]["Permission"];
export type CallItem = components["schemas"]["CallItem"];
export type CallDetail = components["schemas"]["CallDetail"];
export type Approval = components["schemas"]["Approval"];
export type CustomerItem = components["schemas"]["CustomerItem"];
export type CustomerNote = components["schemas"]["Note"];
export type Automation = components["schemas"]["Automation"];
export type AutomationInput = components["schemas"]["AutomationInput"];
export type AutomationRun = components["schemas"]["Run"];
export type Automations = components["schemas"]["Automations"];
export type Newsletter = components["schemas"]["Newsletter"];
export type NewsletterInput = components["schemas"]["NewsletterInput"];
export type NewsletterPerson = components["schemas"]["Person"];
export type NewsletterDraft = components["schemas"]["Suggestion"];
export type Newsletters = components["schemas"]["Newsletters"];
export type Integrations = components["schemas"]["Integrations"];
export type OutboundCalls = components["schemas"]["OutboundCalls"];
export type OutboundCall = components["schemas"]["OutboundCall"];
export type OutboundCallInput = components["schemas"]["OutboundCallInput"];
export type CallingRules = components["schemas"]["CallingRules"];
export type CallPerson = components["schemas"]["CallPerson"];
export type CallSubject = components["schemas"]["CallSubject"];
export type AgreedInput = components["schemas"]["AgreedInput"];
export type Supplier = components["schemas"]["Supplier"];
export type SupplierInput = components["schemas"]["SupplierInput"];
export type Supply = components["schemas"]["Supply"];
export type SupplyInput = components["schemas"]["SupplyInput"];
export type Supplies = components["schemas"]["Supplies"];
export type SupplyOrder = components["schemas"]["Order"];
export type SupplyOrderInput = components["schemas"]["OrderInput"];
export type SubscriptionStanding = components["schemas"]["Standing"];
export type Lead = components["schemas"]["Lead"];
export type Task = components["schemas"]["Task"];
export type CustomerEmail = components["schemas"]["CustomerEmail"];
export type EmailRules = components["schemas"]["EmailRules"];
export type Appointment = components["schemas"]["Appointment"];
export type BookingSettings = components["schemas"]["Settings"];
export type CalendarStatus = components["schemas"]["CalendarStatus"];
export type OwnerCalendar = components["schemas"]["OwnerCalendar"];
export type PhoneNumber = components["schemas"]["PhoneNumber"];
export type NumberOffer = components["schemas"]["NumberOffer"];
export type AvailableNumber = components["schemas"]["AvailableNumber"];
export type Setup = components["schemas"]["Setup"];
export type SetupStep = components["schemas"]["SetupProgress"]["step"];
export type AnsweringRules = components["schemas"]["AnsweringRules"];
export type AnsweringChanges = components["schemas"]["AnsweringChanges"];
export type OwnerLine = components["schemas"]["OwnerLine"];
export type NewOwnerLine = components["schemas"]["NewOwnerLine"];
export type Faq = components["schemas"]["Faq"];
export type Conversation = components["schemas"]["Conversation"];
export type Subscription = components["schemas"]["Subscription"];
export type DashboardSummary = components["schemas"]["DashboardSummary"];
export type Line = components["schemas"]["Line"];
export type BillingDocument = components["schemas"]["Document"];
export type LineItem = components["schemas"]["LineItem"];
export type DocumentOptions = components["schemas"]["DocumentOptions"];
export type KnowledgeFile = components["schemas"]["KnowledgeFile"];
export type KnowledgePassage = components["schemas"]["KnowledgePassage"];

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

async function send(method: string, path: string, body?: unknown, businessId?: string, signal?: AbortSignal): Promise<Response> {
  try {
    return await fetch(`/api/v1${path}`, {
      method,
      ...(signal && { signal }),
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
}

async function request<T>(method: string, path: string, body?: unknown, businessId?: string): Promise<T> {
  const response = await send(method, path, body, businessId);
  if (response.status === 204) return undefined as T;
  if (response.ok && isJson(response)) return await response.json() as T;
  throw await failure(response);
}

const isJson = (response: Response) => /json/.test(response.headers.get("content-type") ?? "");

async function failure(response: Response): Promise<ApiError> {
  const data: unknown = isJson(response) ? await response.json() : null;
  const problem = data as { code?: string; detail?: string; errors?: { field: (string | number)[]; message: string }[] } | null;
  if (problem?.code === "validation_failed") {
    return new ApiError(response.status, problem.code, validationMessage(problem.errors ?? []));
  }
  return new ApiError(
    response.status,
    problem?.code ?? "unknown",
    problem?.detail ?? "The server isn’t answering properly. Try again shortly.",
  );
}

export type ChatEvent =
  | { name: "message.start" | "text.withdrawn"; data: object }
  | { name: "text.delta"; data: { text: string } }
  | { name: "tool.started" | "tool.finished"; data: { label: string | null } }
  | { name: "message.end"; data: { cut_short: boolean } };

/** A reply as it is written. Ends normally only after `message.end`. */
async function* stream(path: string, body: unknown, businessId: string, signal: AbortSignal): AsyncGenerator<ChatEvent> {
  const response = await send("POST", path, body, businessId, signal);
  if (!response.ok || !response.body) throw await failure(response);
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let waiting = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      const events = (waiting + value).split("\n\n");
      waiting = events.pop() ?? ""; // not complete yet
      for (const text of events) {
        const [, name, json] = /^event: (.+)\ndata: (.+)$/.exec(text) ?? [];
        if (!name || !json) continue;
        const data = JSON.parse(json) as { code: string; detail: string };
        if (name === "error") throw new ApiError(response.status, data.code, data.detail);
        yield { name, data } as unknown as ChatEvent;
        if (name === "message.end") return;
      }
    }
  } catch (error) {
    if (error instanceof ApiError) throw error;
  }
  throw new ApiError(0, "interrupted", "The connection was lost before the reply finished. Reload the page to see whether it arrived.");
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T = undefined>(path: string, body?: unknown) => request<T>("POST", path, body),
  put: (path: string, body: unknown) => request<undefined>("PUT", path, body),
  delete: (path: string) => request<undefined>("DELETE", path),
};

/** A file the server makes. */
async function file(path: string, body: unknown, businessId: string): Promise<Blob> {
  const response = await send("POST", path, body, businessId);
  if (!response.ok || isJson(response)) throw await failure(response);
  try {
    return await response.blob();
  } catch {
    throw new ApiError(0, "interrupted", "The connection was lost before the file was complete. Try again.");
  }
}

/** Calls about one business. The server checks that the signed-in person belongs to it. */
export function businessApi(id: string) {
  return {
    get: <T>(path: string) => request<T>("GET", path, undefined, id),
    post: <T>(path: string, body: unknown) => request<T>("POST", path, body, id),
    put: <T>(path: string, body: unknown) => request<T>("PUT", path, body, id),
    patch: <T>(path: string, body: unknown) => request<T>("PATCH", path, body, id),
    delete: (path: string) => request<undefined>("DELETE", path, undefined, id),
    download: (path: string, body: unknown) => file(path, body, id),
    stream: (path: string, body: unknown, signal: AbortSignal) => stream(path, body, id, signal),
  };
}
