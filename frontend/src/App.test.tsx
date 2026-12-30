import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { VoiceSamples } from "./components/VoiceSamples";
import { allSections } from "./navigation";
import { formatPrice, parsePrice } from "./services/money";

const account = { id: "1", email: "owner@example.com", full_name: "Test Owner", businesses: [{ id: "b1", name: "Example Co", status: "onboarding", role: "owner", is_demo: false }] };
const ready = { status: "ready", database: "up", redis: "up", mocked_providers: ["mail"], faults: [] };

const summary = {
  opening: "closed", conversations_today: 2, spending: { used_micros: 4000, limit_micros: 1_000_000 },
  knowledge: { services: 3, prices: 1, answers: 0, suggestions: 4, has_hours: true, has_contact: false },
  recent_conversations: [{ id: "c9", title: "How much is a clean?", updated_at: "2027-01-01T00:00:00Z" }],
};

type Answer = () => Response;
const problem = (status: number, code: string, detail: string): Answer => () =>
  Response.json({ code, detail }, { status, headers: { "content-type": "application/problem+json" } });
const done: Answer = () => new Response(null, { status: 204 });

/** Answers by "METHOD /path". Anything unlisted fails the request. */
function serve(answers: Record<string, Answer>) {
  const all: Record<string, Answer> = {
    "GET /dashboard/summary": () => Response.json(summary),
    "GET /auth/me": () => Response.json(account),
    "GET /health/ready": () => Response.json(ready),
    "GET /tenants/may-add": () => Response.json({ allowed: true, plans: [] }),
    ...answers,
  };
  const fetch = vi.fn(async (url: string, init?: RequestInit) => {
    const asked = `${init?.method ?? "GET"} ${url.replace("/api/v1", "")}`;
    // A key ending in * answers every request that starts with the rest of it.
    const answer = all[asked] ?? Object.entries(all).find(([k]) => k.endsWith("*") && asked.startsWith(k.slice(0, -1)))?.[1];
    if (!answer) throw new TypeError("network error");
    return answer();
  });
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

const signedOut = { "GET /auth/me": problem(401, "not_signed_in", "Sign in to continue.") };

function open(path: string) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[path]}><App /></MemoryRouter>
    </QueryClientProvider>,
  );
}

async function fill(values: Record<string, string>, button: string) {
  for (const [label, value] of Object.entries(values)) {
    fireEvent.change(await screen.findByLabelText(label), { target: { value } });
  }
  fireEvent.click(await screen.findByRole("button", { name: button }));
}

const agree = async () => {
  await screen.findByRole("button", { name: /^Create account/ }); // once the version of the terms is known
  fireEvent.click(screen.getByRole("checkbox", { name: /I agree to the terms and refund rules/ }));
};

Element.prototype.scrollIntoView = vi.fn(); // the test browser has none

afterEach(() => { cleanup(); vi.unstubAllGlobals(); localStorage.clear(); });

test("shows dependency status from a 503 answer", async () => {
  const body = { status: "not_ready", database: "down", redis: "not_configured", mocked_providers: ["llm"], faults: [] };
  serve({ "GET /health/ready": () => Response.json(body, { status: 503 }) });
  open("/");
  expect(await screen.findByText("Not reachable")).toBeTruthy();
  expect(screen.getByText("Not set up")).toBeTruthy();
  expect(screen.getByText(/Development mocks in use: Claude/)).toBeTruthy();
});

test("a fault switch that is on is announced", async () => {
  serve({ "GET /health/ready": () => Response.json({ ...ready, faults: ["claude_off"] }) });
  open("/");
  expect(await screen.findByText(/Fault switch on for testing: Claude switched off/)).toBeTruthy();
});

test("the dashboard shows real figures and none that nothing measures", async () => {
  serve({});
  open("/");
  expect(await screen.findByText("Closed now")).toBeTruthy();
  expect(screen.getByText("From 3 services switched on")).toBeTruthy();
  expect(screen.getByText("Under $0.01")).toBeTruthy(); // not rounded down to nothing
  expect(screen.getByText("4 of 6 done")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Answer a common question, to do" }).getAttribute("href")).toBe("/knowledge/faqs");
  expect(screen.getByRole("link", { name: /How much is a clean/ }).getAttribute("href")).toBe("/assistant/chat?c=c9");
  expect(screen.queryByText(/time saved/i)).toBeNull(); // nothing measures it
});

test("members see no cost, and a failed dashboard can be retried", async () => {
  let works = false;
  serve({ "GET /dashboard/summary": () => works ? Response.json({ ...summary, spending: null }) : problem(500, "internal_error", "Something went wrong.")() });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/"]}><App /></MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("Something went wrong.")).toBeTruthy();
  works = true;
  fireEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByText("Closed now")).toBeTruthy();
  expect(screen.queryByText("Assistant cost today")).toBeNull();
});

test("Escape closes the menu and returns to its button", async () => {
  serve({});
  open("/calls");
  fireEvent.click(await screen.findByRole("button", { name: "Open menu" }));
  fireEvent.keyDown(screen.getByRole("link", { name: "Dashboard" }), { key: "Escape" });
  expect(document.activeElement).toBe(screen.getByRole("button", { name: "Open menu" }));
});

test("says so when the API does not answer", async () => {
  serve({ "GET /auth/me": () => new Response("", { status: 502 }) });
  open("/");
  expect(await screen.findByText(/isn’t answering properly/)).toBeTruthy();
});

test("unbuilt sections say so and show no figures", async () => {
  serve({});
  open("/reports");
  expect(await screen.findByRole("heading", { level: 1, name: "Reports and Analytics" })).toBeTruthy();
  expect(screen.getByText("Not built yet. Planned for phase 4.")).toBeTruthy();
});

// The plan and its usage

const essential = { key: "essential", name: "Essential", price_cents: 2999, call_minutes: 0, chats: 150, extra_minute_cents: null };
const professional = { key: "professional", name: "Professional", price_cents: 5999, call_minutes: 100, chats: 200, extra_minute_cents: 35 };
const period = { starts_at: "2027-01-31T02:00:00Z", ends_at: "2027-02-28T02:00:00Z" };

const billing = { payments: "off", standing: "ok", pays: false, price_cents: null, works_until: null, ends_at: null, next_plan: null, extra_minutes_cap: null };
const onPlan = (changes: object = {}) => ({ ...billing, plan: professional, usage: { ...period, call_minutes: 112, chats: 40 }, plans: [essential, professional, executive], ...changes });
const executive = { ...professional, key: "executive", name: "Executive", price_cents: 12999, call_minutes: 300, chats: 400 };
const paying = { payments: "live", pays: true, price_cents: 5999 };
const leaves = () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  return assign;
};

test("a plan the operator gave shows what is used and charges nothing", async () => {
  serve({ "GET /subscription": () => Response.json(onPlan()) });
  open("/billing");
  expect(await screen.findByRole("heading", { name: "Professional plan" })).toBeTruthy();
  expect(screen.getByText(/You aren’t charged for this plan. This period runs from January 31, 2027 to February 28, 2027/)).toBeTruthy();
  expect(screen.getByText("12 over your allowance. Calls are still answered, and you aren’t charged for extra minutes.")).toBeTruthy();
  expect(screen.getByText("$29.99")).toBeTruthy();
  expect(screen.getByText("No phone answering")).toBeTruthy();
  expect(screen.getAllByText("Your plan")).toHaveLength(1);
  expect(screen.getByText(/isn’t available yet, and nothing is charged/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Choose|Upgrade|Cancel/ })).toBeNull();
});

test("a business with no plan sees its usage without an allowance", async () => {
  serve({ "GET /subscription": () => Response.json(onPlan({ plan: null, usage: { ...period, call_minutes: 7, chats: 0 } })) });
  open("/billing");
  expect(await screen.findByRole("heading", { name: "No plan yet" })).toBeTruthy();
  expect(screen.queryByText("Your plan")).toBeNull();
  expect(screen.queryByText(/^ of \d/)).toBeNull();
});

test("choosing a first plan says the price, then goes to the payment page", async () => {
  const assign = leaves();
  const fetch = serve({
    "GET /subscription": () => Response.json(onPlan({ plan: null, payments: "test", standing: "plan_needed" })),
    "POST /subscription/checkout": () => Response.json({ url: "https://pay.example/1" }),
  });
  open("/billing");
  expect(await screen.findByText(/Choose a plan to start/)).toBeTruthy();
  expect(screen.getByText(/No real money is taken/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Choose Professional" }));
  expect(screen.getByText(/\$59.99 a month, renewing each month until you cancel. Extra call minutes are \$0.35 each/)).toBeTruthy();
  expect(assign).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Go to payment" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://pay.example/1"));
  expect(sent(fetch, "POST", "/subscription/checkout")?.body).toEqual({ plan: "professional" });
});

test("back from paying, the plan is confirmed with the server", async () => {
  serve({
    "GET /subscription": () => Response.json(onPlan({ plan: null, payments: "live", standing: "plan_needed" })),
    "POST /subscription/refresh": () => Response.json(onPlan(paying)),
  });
  open("/billing?paid=1");
  expect(await screen.findByText("Thank you. Your plan has started.")).toBeTruthy();
  expect(screen.getByRole("heading", { name: "Professional plan" })).toBeTruthy();
  expect(screen.getByText(/\$59.99 a month.*It renews on February 28, 2027/)).toBeTruthy();
  expect(screen.getByText(/So far that adds \$4.20 to your next bill/)).toBeTruthy();
});

test("an upgrade shows what is due now before it is paid", async () => {
  const fetch = serve({
    "GET /subscription": () => Response.json(onPlan(paying)),
    "POST /subscription/upgrade-cost": () => Response.json({ due_now_cents: 3456 }),
    "POST /subscription/change": () => problem(402, "card_declined", "Your card was declined, so nothing was changed or charged.")(),
  });
  open("/billing");
  fireEvent.click(await screen.findByRole("button", { name: "Upgrade to Executive" }));
  expect(await screen.findByText("You pay $34.56 now for the rest of this period, then $129.99 a month.")).toBeTruthy();
  expect(sent(fetch, "POST", "/subscription/change")).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "Pay and upgrade" }));
  expect(await screen.findByText(/Your card was declined/)).toBeTruthy();
});

test("an older answer that arrives late doesn't hide the plan just paid for", async () => {
  let late: (response: Response) => void = () => undefined;
  const slow = new Promise<Response>((resolve) => { late = resolve; });
  serve({
    "GET /subscription": () => slow as unknown as Response,
    "POST /subscription/refresh": () => Response.json(onPlan(paying)),
  });
  open("/billing?paid=1");
  expect(await screen.findByRole("heading", { name: "Professional plan" })).toBeTruthy();
  late(Response.json(onPlan({ plan: null, payments: "live", standing: "plan_needed" })));
  await new Promise((resolve) => setTimeout(resolve, 100));
  expect(screen.getByRole("heading", { name: "Professional plan" })).toBeTruthy();
});

test("a smaller plan waits for the next period and can be undone", async () => {
  const fetch = serve({
    "GET /subscription": () => Response.json(onPlan(paying)),
    "POST /subscription/change": () => Response.json(onPlan({ ...paying, next_plan: "essential" })),
  });
  open("/billing");
  fireEvent.click(await screen.findByRole("button", { name: "Move down to Essential" }));
  expect(screen.getByText(/Essential starts on February 28, 2027.*callers can only leave a message/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
  expect(await screen.findByText(/You move to Essential on February 28, 2027/)).toBeTruthy();
  expect(sent(fetch, "POST", "/subscription/change")?.body).toEqual({ plan: "essential" });
  expect(screen.queryByRole("button", { name: /Upgrade/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Keep Professional" })).toBeTruthy();
});

test("cancelling asks first, and can be undone", async () => {
  const fetch = serve({
    "GET /subscription": () => Response.json(onPlan(paying)),
    "POST /subscription/cancel": () => Response.json(onPlan({ ...paying, ends_at: period.ends_at })),
    "POST /subscription/resume": () => Response.json(onPlan(paying)),
  });
  open("/billing");
  fireEvent.click(await screen.findByRole("button", { name: "Cancel subscription" }));
  expect(sent(fetch, "POST", "/subscription/cancel")).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "Cancel at the end of the period" }));
  expect(await screen.findByText(/ends on February 28, 2027 and won’t renew/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Keep my subscription" }));
  expect(await screen.findByText(/It renews on/)).toBeTruthy();
});

test("a declined card says until when things work and leads to the card page", async () => {
  const assign = leaves();
  serve({
    "GET /subscription": () => Response.json(onPlan({ ...paying, standing: "past_due", works_until: "2027-02-05T02:00:00Z" })),
    "POST /subscription/portal": () => Response.json({ url: "https://pay.example/card" }),
  });
  open("/billing");
  expect(await screen.findByText(/works until February 5, 2027/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Upgrade|Move down/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Update your card" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://pay.example/card"));
});

test("the limit on extra minutes can be set and removed", async () => {
  const fetch = serve({
    "GET /subscription": () => Response.json(onPlan({ ...paying, extra_minutes_cap: 5 })),
    "PUT /subscription/extra-minutes-cap": () => Response.json(onPlan(paying)),
  });
  open("/billing");
  expect(await screen.findByText(/You’ve reached your limit, so callers are asked to leave a message/)).toBeTruthy();
  expect(screen.getByText(/at most \$1.75 a period/)).toBeTruthy();
  await fill({ "Extra minutes allowed each period": "" }, "Save limit");
  await waitFor(() => expect(sent(fetch, "PUT", "/subscription/extra-minutes-cap")?.body).toEqual({ minutes: null }));
});

test("an admin sees the plan but can't pay or change it", async () => {
  serve({
    "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }),
    "GET /subscription": () => Response.json(onPlan(paying)),
  });
  open("/billing");
  expect(await screen.findByText("Only an owner can choose or change the plan.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Upgrade|Cancel|Card|Save limit/ })).toBeNull();
});

test("a member can't see the plan", async () => {
  serve({ "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "member" }] }) });
  open("/billing");
  expect(await screen.findByText("Only an owner or admin can see the plan and its usage.")).toBeTruthy();
});

// Calls, customers and decisions

const aCall = {
  id: "k1", direction: "inbound", started_at: "2027-01-04T15:00:00Z", from_number: "+13125550177", customer_id: "p1", customer_name: "Dana Reyes",
  status: "completed", duration_seconds: 95, transfer_status: "unanswered", screened_as_spam: false, fallback: null, caller_name_differs: false,
  summary: { source: "claude", caller_name: "Dana Reyes", reason: "A deep clean next Friday.", summary: "Dana asked the deep clean price.", message: "Please call me back.", urgent: true },
};
const anApproval = {
  id: "a1", created_at: "2027-01-04T15:02:00Z", kind: "booking", details: "Deep clean, next Friday morning.", status: "pending",
  decided_at: null, call_id: "k1", customer_id: "p1", customer_name: "Dana Reyes", from_number: "+13125550177",
};

test("the call history lists calls with what happened", async () => {
  serve({ "GET /calls": () => Response.json([aCall]) });
  open("/calls");
  expect(await screen.findByText("Dana Reyes")).toBeTruthy();
  expect(screen.getByText("A deep clean next Friday.")).toBeTruthy();
  expect(screen.getByText("Urgent")).toBeTruthy();
  expect(screen.getByText("Transfer not answered")).toBeTruthy();
  expect(screen.getByText(/1 min 35 s/)).toBeTruthy();
});

test("a call shows its summary, transcript and decisions, and a decision is recorded", async () => {
  let decided = false;
  const fetch = serve({
    "GET /calls/k1": () => Response.json({
      ...aCall, transcript_expires_at: "2027-04-04T15:00:00Z",
      transcript: [{ speaker: "caller", text: "How much is a deep clean?" }, { speaker: "assistant", text: "It is $220." }],
      approvals: [decided ? { ...anApproval, status: "approved", decided_at: "2027-01-04T16:00:00Z" } : anApproval],
    }),
    "POST /approvals/a1/decision": () => { decided = true; return Response.json({ ...anApproval, status: "approved" }); },
    "GET /approvals": () => Response.json([]),
  });
  open("/calls/k1");
  expect(await screen.findByText("Dana asked the deep clean price.")).toBeTruthy();
  expect(screen.getByText("Please call me back.")).toBeTruthy();
  expect(screen.getByText("It is $220.")).toBeTruthy();
  expect(screen.getByText(/doesn’t book anything or contact the caller/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  expect(await screen.findByText("Approved")).toBeTruthy();
  expect(sent(fetch, "POST", "/approvals/a1/decision")?.body).toEqual({ decision: "approved" });
});

test("a caller who gave another name is flagged, and nothing changes until the owner chooses", async () => {
  let settled = false;
  const brian = { ...aCall, customer_name: "Jason", caller_name_differs: true, summary: { ...aCall.summary, caller_name: "Brian Williams" } };
  const fetch = serve({
    "GET /calls/k1": () => Response.json({
      ...(settled ? { ...brian, customer_id: "p9", customer_name: "Brian Williams", caller_name_differs: false } : brian),
      transcript_expires_at: "2027-04-04T15:00:00Z", transcript: null, approvals: [],
    }),
    "POST /calls/k1/caller-name": () => { settled = true; return Response.json({ ...brian, caller_name_differs: false }); },
  });
  open("/calls/k1");
  expect(await screen.findByText(/this number is saved as/)).toBeTruthy();
  expect(screen.getByRole("button", { name: "Rename Jason to Brian Williams" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Keep it as Jason" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Make Brian Williams a new customer" }));
  await waitFor(() => expect(screen.queryByText(/this number is saved as/)).toBeNull());
  expect(sent(fetch, "POST", "/calls/k1/caller-name")?.body).toEqual({ choice: "new_customer" });
});

const dana = {
  id: "p1", display_name: "Dana Reyes", source: "phone", address: null, merged_into_id: null, calls: 2,
  contacts: [{ id: "x1", kind: "phone", value: "+13125550177" }], first_seen_at: "2027-01-01T00:00:00Z", last_call_at: "2027-01-04T15:00:00Z",
};
const sam = { ...dana, id: "p2", display_name: "Sam Okafor", source: "manual", calls: 0, last_call_at: null, contacts: [{ id: "x2", kind: "email", value: "sam@example.org" }] };

test("customers are listed and searched", async () => {
  const fetch = serve({ "GET /customers": () => Response.json([dana, sam]), "GET /customers?q=okafor": () => Response.json([sam]) });
  open("/customers");
  expect(await screen.findByText("Dana Reyes")).toBeTruthy();
  expect(screen.getByText(/2 calls/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Search"), { target: { value: "okafor" } });
  await waitFor(() => expect(screen.queryByText("Dana Reyes")).toBeNull());
  expect(screen.getByText("Sam Okafor")).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => String(url).endsWith("/customers?q=okafor"))).toBe(true);
});

test("an owner adds a customer and lands on their record", async () => {
  const fetch = serve({
    "GET /customers": () => Response.json([]),
    "POST /customers": () => Response.json(sam, { status: 201 }),
    "GET /customers/p2": () => Response.json(sam),
    "GET /customers/p2/notes": () => Response.json([]),
    "GET /leads?customer_id=p2": () => Response.json([]),
    "GET /tasks?status=open&customer_id=p2": () => Response.json([]),
    "GET /appointments?customer_id=p2": () => Response.json([]),
    "GET /documents?customer_id=p2": () => Response.json([]),
    "GET /calls?customer_id=p2": () => Response.json([]),
  });
  open("/customers");
  fireEvent.click(await screen.findByRole("button", { name: "Add a customer" }));
  await fill({ Name: "Sam Okafor", "Email (optional)": "sam@example.org" }, "Add customer");
  expect(await screen.findByRole("heading", { name: "Notes" })).toBeTruthy();
  expect(sent(fetch, "POST", "/customers")?.body).toEqual({ display_name: "Sam Okafor", phone: "", email: "sam@example.org", address: "" });
});

test("a customer's record keeps notes and explains a number that belongs to someone else", async () => {
  let notes: unknown[] = [];
  const fetch = serve({
    "GET /customers/p1": () => Response.json(dana),
    "GET /customers/p1/notes": () => Response.json(notes),
    "POST /customers/p1/notes": () => { notes = [{ id: "n1", body: "Gate code is on the fridge.", written_at: "2027-01-05T10:00:00Z", written_by: "Ana Owner" }]; return Response.json(notes, { status: 201 }); },
    "POST /customers/p1/contacts": problem(409, "contact_taken", "Another customer has this phone number. If they are the same person, merge the two."),
    "GET /leads?customer_id=p1": () => Response.json([]),
    "GET /tasks?status=open&customer_id=p1": () => Response.json([]),
    "GET /appointments?customer_id=p1": () => Response.json([]),
    "GET /documents?customer_id=p1": () => Response.json([]),
    "GET /calls?customer_id=p1": () => Response.json([aCall]),
  });
  open("/customers/p1");
  expect(await screen.findByText("+13125550177")).toBeTruthy();
  expect(screen.getByText(/The assistant never sees notes/)).toBeTruthy();
  await fill({ "New note": "Gate code is on the fridge." }, "Add note");
  expect(await screen.findByText("Gate code is on the fridge.")).toBeTruthy();
  expect(sent(fetch, "POST", "/customers/p1/notes")?.body).toEqual({ body: "Gate code is on the fridge." });
  await fill({ "Number or address": "+13125550142" }, "Add");
  expect(await screen.findByText(/merge the two/)).toBeTruthy();
});

test("merging asks first, then sends the duplicate, and says so even if a list fails to reload", async () => {
  const fetch = serve({
    "GET /customers/p1": () => Response.json(dana),
    "GET /customers/p1/notes": () => Response.json([]),
        "GET /calls?customer_id=p1": () => Response.json([]),
    "GET /customers?q=sam": () => Response.json([dana, sam]),
    "POST /customers/p1/merge": () => Response.json(dana),
  });
  open("/customers/p1");
  fireEvent.change(await screen.findByLabelText("Find the duplicate"), { target: { value: "sam" } });
  fireEvent.click(await screen.findByRole("button", { name: "Choose" }));  // Dana herself is not offered
  expect(screen.getByText(/can’t be undone/)).toBeTruthy();
  expect(sent(fetch, "POST", "/customers/p1/merge")).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "Merge" }));
  expect(await screen.findByText("Merged.")).toBeTruthy();
  expect(sent(fetch, "POST", "/customers/p1/merge")?.body).toEqual({ other_id: "p2" });
});

const aLead = {
  id: "l1", customer_id: "p1", customer_name: "Dana Reyes", call_id: "k1", title: "Deep clean, next Friday", stage: "new",
  source: "call", estimated_value_cents: null, created_at: "2027-01-04T15:05:00Z", closed_at: null,
};

test("leads are listed open first, and their stage changes in place", async () => {
  let stage = "new";
  const fetch = serve({
    "GET /leads?stage=open": () => Response.json([{ ...aLead, stage }]),
    "GET /leads": () => Response.json([{ ...aLead, stage }]),
    "PATCH /leads/l1": () => { stage = "quoted"; return Response.json({ ...aLead, stage }); },
  });
  open("/leads");
  expect(await screen.findByText("Deep clean, next Friday")).toBeTruthy();
  expect(screen.getByText(/No estimate/)).toBeTruthy();
  expect(screen.getByText(/never counted as revenue/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Stage of Deep clean, next Friday"), { target: { value: "quoted" } });
  await waitFor(() => expect(sent(fetch, "PATCH", "/leads/l1")?.body).toEqual({ stage: "quoted" }));
  fireEvent.click(screen.getByRole("button", { name: "All" }));
  expect(await screen.findByDisplayValue("Quoted")).toBeTruthy();
});

test("an estimate is typed in dollars and sent in cents, and nonsense is refused", async () => {
  const fetch = serve({
    "GET /leads?stage=open": () => Response.json([aLead]),
    "PATCH /leads/l1": () => Response.json({ ...aLead, estimated_value_cents: 24950 }),
  });
  open("/leads");
  fireEvent.click(await screen.findByRole("button", { name: "Edit" }));
  await fill({ "Estimate (optional)": "about 200" }, "Save");
  expect(await screen.findByText(/Enter the estimate in dollars/)).toBeTruthy();
  expect(sent(fetch, "PATCH", "/leads/l1")).toBeUndefined();
  await fill({ "Estimate (optional)": "$249.50" }, "Save");
  await waitFor(() => expect(sent(fetch, "PATCH", "/leads/l1")?.body).toEqual({ title: "Deep clean, next Friday", estimated_value_cents: 24950 }));
});

test("a lead is added for a customer found by search", async () => {
  const fetch = serve({
    "GET /leads?stage=open": () => Response.json([]),
    "GET /customers?q=dana": () => Response.json([dana]),
    "POST /leads": () => Response.json(aLead, { status: 201 }),
  });
  open("/leads");
  fireEvent.click(await screen.findByRole("button", { name: "Add a lead" }));
  await fill({ "What they want": "Window clean" }, "Add lead");
  expect(await screen.findByText("Choose the customer first.")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Customer"), { target: { value: "dana" } });
  fireEvent.click(await screen.findByRole("button", { name: "Dana Reyes" }));
  await fill({ "What they want": "Window clean", "Estimate (optional)": "120" }, "Add lead");
  await waitFor(() => expect(sent(fetch, "POST", "/leads")?.body).toEqual({ customer_id: "p1", title: "Window clean", estimated_value_cents: 12000 }));
});

test("the dashboard shows estimates as estimates, apart from revenue", async () => {
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, leads: { open: 3, estimated_value_cents: 30000, without_estimate: 1, won_last_30_days: 2 } }) });
  open("/");
  expect(await screen.findByText("Estimated value of open leads")).toBeTruthy();
  expect(screen.getByText("$300.00")).toBeTruthy();
  expect(screen.getByText("Your own estimates, not revenue. 1 without an estimate")).toBeTruthy();
});

const aTask = {
  id: "t1", title: "Call back +13125550177", notes: "Wants Friday.", customer_id: "p1", customer_name: "Dana Reyes", call_id: "k1",
  source: "call", due_at: "2020-01-01T15:00:00Z", remind_at: null, reminded_at: null, done_at: null, created_at: "2019-12-31T00:00:00Z",
};

test("tasks show what's overdue and are ticked off", async () => {
  const fetch = serve({
    "GET /tasks?status=open": () => Response.json([aTask]),
    "PATCH /tasks/t1": () => Response.json({ ...aTask, done_at: "2027-01-05T00:00:00Z" }),
  });
  open("/tasks");
  expect(await screen.findByText("Call back +13125550177")).toBeTruthy();
  expect(screen.getByText(/Overdue:/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "From a call" }).getAttribute("href")).toBe("/calls/k1");
  fireEvent.click(screen.getByLabelText("Done: Call back +13125550177"));
  await waitFor(() => expect(sent(fetch, "PATCH", "/tasks/t1")?.body).toEqual({ done: true }));
});

test("editing a task's words leaves a past reminder alone", async () => {
  const fetch = serve({
    "GET /tasks?status=open": () => Response.json([{ ...aTask, remind_at: "2020-01-01T14:00:00Z", reminded_at: "2020-01-01T14:00:05Z" }]),
    "PATCH /tasks/t1": () => Response.json(aTask),
  });
  open("/tasks");
  expect(await screen.findByText("Reminder sent")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  await fill({ Task: "Call Dana back" }, "Save");
  await waitFor(() => expect(sent(fetch, "PATCH", "/tasks/t1")?.body).toEqual({ title: "Call Dana back", notes: "Wants Friday." }));
});

test("a new task sends its times with their time zone", async () => {
  const fetch = serve({ "GET /tasks?status=open": () => Response.json([]), "POST /tasks": () => Response.json(aTask, { status: 201 }) });
  open("/tasks");
  fireEvent.click(await screen.findByRole("button", { name: "Add a task" }));
  await fill({ Task: "Order supplies", "Email me a reminder at (optional)": "2027-03-01T08:30" }, "Add task");
  await waitFor(() => expect(sent(fetch, "POST", "/tasks")).toBeTruthy());
  expect(sent(fetch, "POST", "/tasks")?.body).toEqual({
    title: "Order supplies", notes: "", customer_id: null, due_at: null, remind_at: new Date("2027-03-01T08:30").toISOString(),
  });
});

test("the dashboard counts tasks", async () => {
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, tasks: { open: 4, overdue: 1, due_today: 2 } }) });
  open("/");
  expect(await screen.findByText("Past their due time")).toBeTruthy();
  expect(screen.getByText("Due later today")).toBeTruthy();
});

const anEmail = {
  id: "e1", category: "assistant", status: "draft", to_email: "dana.w@example.org", address_from_caller: true,
  subject: "Our cleaning checklist", body: "Here is what a standard clean covers.", customer_id: "p1", customer_name: "Dana Reyes",
  appointment_id: null, call_id: "k1", held_reason: null, sent_by_rule: false, created_at: "2027-01-04T15:00:00Z", approved_at: null, sent_at: null,
};
const rulesOff = { appointment_confirmed: "off", appointment_changed: "off", appointment_reminder: "off" };

test("an assistant's draft email is checked, corrected and sent", async () => {
  const fetch = serve({
    "GET /emails?status=waiting": () => Response.json([anEmail]),
    "GET /emails/rules": () => Response.json(rulesOff),
    "PATCH /emails/e1": () => Response.json({ ...anEmail, to_email: "dana@example.org", address_from_caller: false }),
    "POST /emails/e1/send": () => Response.json({ ...anEmail, status: "queued" }),
  });
  open("/email");
  expect(await screen.findByText("Our cleaning checklist")).toBeTruthy();
  expect(screen.getByText("Your assistant wrote this. Check every detail before sending.")).toBeTruthy();
  expect(screen.getByText(/heard on the call: check the spelling/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "The call" }).getAttribute("href")).toBe("/calls/k1");
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  await fill({ To: "dana@example.org" }, "Save");
  await waitFor(() => expect(sent(fetch, "PATCH", "/emails/e1")?.body).toEqual({
    to_email: "dana@example.org", subject: "Our cleaning checklist", body: "Here is what a standard clean covers.",
  }));
  fireEvent.click(await screen.findByRole("button", { name: "Send" }));
  await waitFor(() => expect(sent(fetch, "POST", "/emails/e1/send")).toBeTruthy());
});

test("a new email is sent now or kept as a draft", async () => {
  const fetch = serve({
    "GET /emails?status=waiting": () => Response.json([]),
    "GET /emails/rules": () => Response.json(rulesOff),
    "POST /emails": () => Response.json(anEmail, { status: 201 }),
  });
  open("/email");
  expect(await screen.findByText("No emails are waiting for you.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Write an email" }));
  await fill({ To: "sam@example.org", Subject: "Your keys", Message: "In the lockbox." }, "Save as draft");
  await waitFor(() => expect(sent(fetch, "POST", "/emails")?.body).toEqual({
    subject: "Your keys", body: "In the lockbox.", to_email: "sam@example.org", customer_id: null, send: false,
  }));
});

test("sent emails say whether a rule sent them, and owners set the rules", async () => {
  const fetch = serve({
    "GET /emails?status=waiting": () => Response.json([]),
    "GET /emails?status=sent": () => Response.json([{
      ...anEmail, id: "e2", category: "appointment_confirmed", status: "sent", subject: "Your appointment is confirmed",
      address_from_caller: false, call_id: null, sent_by_rule: true, sent_at: "2027-01-04T16:00:00Z",
    }]),
    "GET /emails/rules": () => Response.json(rulesOff),
    "PUT /emails/rules": () => Response.json({ ...rulesOff, appointment_reminder: "send" }),
  });
  open("/email");
  fireEvent.click(await screen.findByRole("button", { name: "Sent" }));
  expect(await screen.findByText("Your appointment is confirmed")).toBeTruthy();
  expect(screen.getByText(/Sent by your rule/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  fireEvent.change(screen.getByLabelText("The day before an appointment"), { target: { value: "send" } });
  await waitFor(() => expect(sent(fetch, "PUT", "/emails/rules")?.body).toEqual({ category: "appointment_reminder", mode: "send" }));
  expect(await screen.findByText("Saved")).toBeTruthy();
});

test("an admin sees the rules but can't change them", async () => {
  serve({
    "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }),
    "GET /emails?status=waiting": () => Response.json([]),
    "GET /emails/rules": () => Response.json({ ...rulesOff, appointment_confirmed: "draft" }),
  });
  open("/email");
  expect(await screen.findByText("Only an owner can change these.")).toBeTruthy();
  expect(await screen.findByText("Make a draft for me to check")).toBeTruthy();
  expect(screen.queryByLabelText("When an appointment is confirmed")).toBeNull();
});

const aLine = { position: 1, description: "Office cleaning", quantity: "1.00", unit_price_cents: 45000, line_total_cents: 45000, service_id: "s2", price_exception: true };
const aDraft = {
  id: "d1", kind: "quote", status: "draft", number: null, source: "assistant", customer_id: "p1", customer_name: "Dana Reyes", quote_id: null,
  currency: "USD", tax_label: "Sales tax", tax_rate_bp: 825, notes: null, subtotal_cents: 45000, tax_cents: 3713, total_cents: 48713,
  issued_on: null, valid_until: null, due_on: null, paid_on: null, created_at: "2027-01-01T00:00:00Z", lines: [aLine], sends: [],
};
const options = {
  accent_color: "#0f766e", has_logo: false, tax_label: "Sales tax", tax_rate_bp: 825, quote_valid_days: 30, payment_terms_days: 14,
  footer: null, next_quote_number: 1, next_invoice_number: 1,
};

test("a draft with prices not from stored records is issued only once they are confirmed", async () => {
  const fetch = serve({
    "GET /documents/d1": () => Response.json(aDraft),
    "POST /documents/d1/issue": () => Response.json({ ...aDraft, status: "issued", number: "Q-0001", issued_on: "2027-01-02", valid_until: "2027-02-01" }),
  });
  open("/quotes/d1");
  expect(await screen.findByRole("heading", { name: "Draft quote" })).toBeTruthy();
  expect(screen.getByText("Not your stored price")).toBeTruthy();
  expect(screen.getByText(/drafted by the assistant on a call/)).toBeTruthy();
  expect(screen.getByText("$487.13")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Preview PDF" }).getAttribute("href")).toBe("/api/v1/documents/d1/pdf?business=b1");
  const issue = screen.getByRole("button", { name: "Issue quote" });
  expect((issue as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByLabelText("I’ve checked the price that isn’t my stored price"));
  fireEvent.click(issue);
  await waitFor(() => expect(sent(fetch, "POST", "/documents/d1/issue")?.body).toEqual({ confirm_exceptions: true }));
});

test("a new quote takes stored prices and marks one that was changed", async () => {
  const fetch = serve({
    "GET /documents": () => Response.json([aDraft]),
    "GET /documents/settings": () => Response.json(options),
    "GET /customers?q=dana": () => Response.json([dana]),
    "GET /services": () => Response.json([
      { id: "s1", name: "Standard home clean", price_type: "fixed", price_minor: 12000, currency: "USD", active: true },
      { id: "s2", name: "Office cleaning", price_type: "quote_only", price_minor: null, currency: "USD", active: true },
    ]),
    "POST /documents": () => Response.json({ ...aDraft, id: "d2", source: "manual" }, { status: 201 }),
    "GET /documents/d2": () => Response.json({ ...aDraft, id: "d2", source: "manual" }),
  });
  open("/quotes");
  expect(await screen.findByRole("heading", { name: "Prepared for you to check" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "New quote" }));
  fireEvent.change(await screen.findByLabelText("Customer"), { target: { value: "dana" } });
  fireEvent.click(await screen.findByRole("button", { name: "Dana Reyes" }));
  await screen.findByRole("option", { name: "Standard home clean" });
  fireEvent.change(screen.getByLabelText("Line 1"), { target: { value: "s1" } });
  expect((screen.getByLabelText("Unit price") as HTMLInputElement).value).toBe("120.00");
  expect(screen.getByText("Your stored price")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Quantity"), { target: { value: "2" } });
  fireEvent.change(screen.getByLabelText("Unit price"), { target: { value: "100" } });
  expect(screen.getByText(/Not your stored price/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save draft quote" }));
  await waitFor(() => expect(sent(fetch, "POST", "/documents")).toBeTruthy());
  expect(sent(fetch, "POST", "/documents")?.body).toEqual({
    kind: "quote", customer_id: "p1", notes: "", tax_rate_bp: 825,
    lines: [{ service_id: "s1", description: "Standard home clean", quantity: "2", unit_price_cents: 10000 }],
  });
});

const invoiceFigures = {
  outstanding: 2, overdue: 1, outstanding_amounts: [{ currency: "USD", cents: 48000 }],
  paid_last_30_days: [{ currency: "USD", cents: 24000 }], quotes_to_check: 1,
  received_last_30_days: null, card_payments: "off",
};

test.each([
  ["off", null, null],
  ["test", [{ currency: "USD", cents: 9900 }], "Test payments, last 30 days"],
  ["live", [{ currency: "USD", cents: 9900 }], "Revenue received, last 30 days"],
])("with card payments %s, revenue stays apart from invoices marked paid", async (card_payments, received_last_30_days, label) => {
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, invoices: { ...invoiceFigures, card_payments, received_last_30_days } }) });
  open("/");
  expect(await screen.findByText("$480.00, 1 past due")).toBeTruthy();
  expect(screen.getByText("$240.00")).toBeTruthy();
  expect(screen.getByText("Quotes to check")).toBeTruthy();
  expect(screen.queryByText("$99.00") != null).toBe(label != null);
  if (label) expect(screen.getByText(label)).toBeTruthy();
  if (label !== "Revenue received, last 30 days") expect(screen.queryByText(/Revenue received/)).toBeNull();
  expect(screen.queryByText("Not built yet")).toBeNull();
});

const token = "t".repeat(43);
const bill = { business: "Example Co", number: "1001", total_cents: 24000, currency: "USD", due_on: "2027-01-15", state: "payable", mode: "live" };

function leaving() {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  return assign;
}

test("a customer opens a payment link without signing in and is sent to Stripe’s page", async () => {
  const assign = leaving();
  const fetch = serve({ ...signedOut, "POST /pay/view": () => Response.json(bill), "POST /pay/start": () => Response.json({ url: "https://checkout.example/1" }) });
  open(`/pay#${token}`);
  expect(await screen.findByRole("heading", { name: "Example Co" })).toBeTruthy();
  expect(screen.queryByText(/test page/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Pay $240.00 by card" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://checkout.example/1"));
  expect(sent(fetch, "POST", "/pay/view")?.body).toEqual({ token, check: false });
  expect(fetch.mock.calls.every(([url]) => !url.includes(token))).toBe(true); // never in an address a server logs
});

test.each([
  ["paid", "Paid. Thank you."],
  ["processing", /being processed/],
  ["void", /cancelled, so there is nothing to pay/],
  ["unavailable", /can’t be paid by card right now/],
])("a payment page for an invoice that is %s has no pay button", async (state, words) => {
  const fetch = serve({ ...signedOut, "POST /pay/view": () => Response.json({ ...bill, state, mode: "test" }) });
  open(`/pay?done=1#${token}`);
  expect(await screen.findByText(words)).toBeTruthy();
  expect(screen.getByText(/No real money is taken/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Pay/ })).toBeNull();
  expect(sent(fetch, "POST", "/pay/view")?.body).toEqual({ token, check: true });
});

test("a broken payment link says so", async () => {
  serve({ ...signedOut, "POST /pay/view": problem(404, "no_such_link", "This payment link isn't valid. Check the address.") });
  open("/pay#short");
  expect(await screen.findByText("This link is incomplete")).toBeTruthy();
  cleanup();
  open(`/pay#${token}`);
  expect(await screen.findByText(/This payment link isn't valid/)).toBeTruthy();
});

test("an owner connects Stripe, comes back and can switch payments off", async () => {
  const assign = leaving();
  let now = { mode: "live", state: "none", enabled: true, fee_bp: 100 };
  const fetch = serve({
    "GET /online-payments": () => Response.json(now),
    "POST /online-payments/connect": () => Response.json({ url: "https://connect.example/1" }),
    "POST /online-payments/refresh": () => Response.json(now),
    "PUT /online-payments/enabled": () => { now = { ...now, enabled: false }; return Response.json(now); },
  });
  open("/settings/payments");
  expect(await screen.findByText("Not connected")).toBeTruthy();
  expect(screen.getByText(/The site keeps 1% of each payment/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Connect Stripe" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://connect.example/1"));
  cleanup();
  now = { ...now, state: "ready" };
  open("/settings/payments?back=1");
  expect(await screen.findByText("On: customers can pay by card")).toBeTruthy();
  await waitFor(() => expect(sent(fetch, "POST", "/online-payments/refresh")).toBeTruthy());
  const stop = screen.getByRole<HTMLButtonElement>("button", { name: "Stop taking card payments" });
  await waitFor(() => expect(stop.disabled).toBe(false));
  fireEvent.click(stop);
  expect(await screen.findByText("Off: payment links don’t work")).toBeTruthy();
});

const anAppointment = {
  id: "a1", title: "Standard home clean", notes: null, customer_id: "p1", customer_name: "Dana Reyes", service_id: "s1",
  service_name: "Standard home clean", call_id: "k1", starts_at: "2027-01-04T16:00:00Z", ends_at: "2027-01-04T18:00:00Z",
  status: "pending", source: "assistant", decided_at: null, created_at: "2027-01-01T00:00:00Z",
};
const calendar = {
  "GET /appointments?status=pending*": () => Response.json([anAppointment]),
  "GET /appointments?status=confirmed*": () => Response.json([]),
  "GET /appointments/settings": () => Response.json({ buffer_minutes: 15, booking_days_ahead: 30 }),
  "GET /calendar/connections": () => Response.json({ connections: [], available: { apple: true, google: false, microsoft: false, mock: false }, max_connections: 5 }),
};

test("a time the assistant held is approved on the calendar", async () => {
  const fetch = serve({
    ...calendar,
    "POST /appointments/a1/decision": () => Response.json({ ...anAppointment, status: "confirmed" }),
  });
  open("/calendar");
  expect(await screen.findByText("Standard home clean")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Held on a call" }).getAttribute("href")).toBe("/calls/k1");
  expect(screen.getByText("Waiting for approval")).toBeTruthy();
  expect(screen.getByText("Nothing booked.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Approve" }));
  await waitFor(() => expect(sent(fetch, "POST", "/appointments/a1/decision")?.body).toEqual({ decision: "approved" }));
});

test("a free time fills in a new appointment's start", async () => {
  const free = "2027-01-04T15:00:00Z";
  const fetch = serve({
    ...calendar,
    "GET /services": () => Response.json([
      { id: "s1", name: "Standard home clean", duration_minutes: 120, active: true },
      { id: "s2", name: "Office cleaning", duration_minutes: null, active: true },
    ]),
    "GET /appointments/free-times?service_id=s1": () => Response.json({ minutes: 120, times: [free] }),
    "POST /appointments": () => Response.json({ ...anAppointment, status: "confirmed" }, { status: 201 }),
  });
  open("/calendar");
  fireEvent.click(await screen.findByRole("button", { name: "Add an appointment" }));
  await screen.findByRole("option", { name: "Standard home clean (120 min)" });
  const what = screen.getByLabelText("What");
  expect([...(what as HTMLSelectElement).options].map((o) => o.text)).toEqual(["Standard home clean (120 min)", "Something else"]);
  fireEvent.change(what, { target: { value: "s1" } });
  fireEvent.click(await screen.findByRole("button", { name: /Mon, Jan 4/ }));
  fireEvent.click(screen.getByRole("button", { name: "Add appointment" }));
  await waitFor(() => expect(sent(fetch, "POST", "/appointments")).toBeTruthy());
  expect(sent(fetch, "POST", "/appointments")?.body).toEqual({ starts_at: free.replace("Z", ".000Z"), notes: "", customer_id: null, service_id: "s1" });
});

const connected = {
  id: "c1", provider: "apple", account_name: "owner@example.com", write_calendar_id: null, write_calendar_name: null, busy_calendar_ids: [],
  last_synced_at: null, problem: null, problem_at: null, connected_at: "2027-01-01T00:00:00Z",
};
const home = "https://p01-caldav.icloud.com/1/calendars/home/";
const work = "https://p01-caldav.icloud.com/1/calendars/work/";

test("an Apple calendar is connected with an app-specific password, then chosen", async () => {
  let state: object = { connections: [], available: { apple: true, google: false, microsoft: false, mock: false }, max_connections: 5 };
  const fetch = serve({
    ...calendar,
    "GET /calendar/connections": () => Response.json(state),
    "POST /calendar/connections/apple": () => {
      state = { ...state, connections: [connected] };
      return Response.json(state, { status: 201 });
    },
    "GET /calendar/connections/c1/calendars": () => Response.json([
      { id: home, name: "Home", writable: true },
      { id: work, name: "Work", writable: true },
      { id: "h", name: "US Holidays", writable: false },
    ]),
    "PUT /calendar/connections/c1/calendars": () => Response.json(state),
  });
  open("/calendar");
  expect(await screen.findByText(/Google can’t be connected on this site yet/)).toBeTruthy();
  expect(screen.queryByText(/Outlook/)).toBeNull(); // not offered, so not mentioned
  expect((screen.getByRole("button", { name: "Connect Google Calendar" }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Connect Apple iCloud" }));
  await fill({ "Apple ID": "owner@example.com", "App-specific password": "abcd-efgh-ijkl-mnop" }, "Connect");
  await waitFor(() => expect(sent(fetch, "POST", "/calendar/connections/apple")?.body)
    .toEqual({ apple_id: "owner@example.com", app_password: "abcd-efgh-ijkl-mnop" }));
  expect(await screen.findByText("Put appointments in")).toBeTruthy();
  // Only calendars that take events can be chosen for appointments; any can block times.
  expect(screen.getAllByRole("radio").map((r) => (r as HTMLInputElement).value)).toEqual([home, work, ""]);
  fireEvent.click(screen.getByRole("radio", { name: "Home" }));
  fireEvent.click(screen.getByRole("checkbox", { name: "Work" }));
  fireEvent.click(screen.getByRole("button", { name: "Save calendars" }));
  await waitFor(() => expect(sent(fetch, "PUT", "/calendar/connections/c1/calendars")?.body)
    .toEqual({ write_calendar_id: home, busy_calendar_ids: [work] }));
});

test("a calendar that no longer accepts its sign-in says so", async () => {
  serve({
    ...calendar,
    "GET /calendar/connections": () => Response.json({
      connections: [{ ...connected, write_calendar_id: home, write_calendar_name: "Home", busy_calendar_ids: [home], problem: "signed_out" }],
      available: { apple: true, google: true, microsoft: true, mock: false }, max_connections: 5,
    }),
  });
  open("/calendar");
  expect(await screen.findByText(/no longer accepts the sign-in/)).toBeTruthy();
  expect((screen.getByRole("button", { name: "Sync now" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/Appointments go to “Home”/)).toBeTruthy();
});

test("several calendar accounts: one takes appointments, the others block times", async () => {
  const gmail = "owner@gmail.example";
  const apple = { ...connected, write_calendar_id: home, write_calendar_name: "Home", busy_calendar_ids: [home, work], last_synced_at: "2027-01-01T00:00:00Z" };
  const google = { ...connected, id: "c2", provider: "google", account_name: gmail, busy_calendar_ids: [gmail], last_synced_at: "2027-01-01T00:00:00Z" };
  const fetch = serve({
    ...calendar,
    "GET /calendar/connections": () => Response.json({
      connections: [apple, google], available: { apple: true, google: true, microsoft: true, mock: false }, max_connections: 2,
    }),
    "GET /calendar/connections/c2/calendars": () => Response.json([{ id: gmail, name: "Owner", writable: true }]),
    "PUT /calendar/connections/c2/calendars": () => Response.json({}),
    "POST /calendar/sync": () => new Response(null, { status: 202 }),
  });
  open("/calendar");
  expect(await screen.findByText(/Appointments go to “Home”, and 1 calendar blocks times/)).toBeTruthy();
  expect(screen.getByText(/1 calendar blocks times. Appointments go to another calendar/)).toBeTruthy();
  expect(screen.getByText("Up to 2 calendar accounts can be connected.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add another calendar" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Sync now" }));
  await waitFor(() => expect(sent(fetch, "POST", "/calendar/sync")).toBeTruthy());

  // Sending appointments to Google says they move off Apple.
  const [, second] = screen.getAllByRole("button", { name: "Change calendars" });
  if (!second) throw new Error("two accounts expected");
  fireEvent.click(second);
  expect(await screen.findByRole("radio", { name: /Keep them in Apple iCloud \(Home\)/ })).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: "Owner" }));
  expect(screen.getByText(/Appointments will move here from Apple iCloud/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Save calendars" }));
  await waitFor(() => expect(sent(fetch, "PUT", "/calendar/connections/c2/calendars")?.body)
    .toEqual({ write_calendar_id: gmail, busy_calendar_ids: [] }));
});

test("with no calendar taking appointments the page says so, and another can be added", async () => {
  serve({
    ...calendar,
    "GET /calendar/connections": () => Response.json({
      connections: [{ ...connected, busy_calendar_ids: [home] }],
      available: { apple: true, google: true, microsoft: false, mock: false }, max_connections: 5,
    }),
  });
  open("/calendar");
  expect(await screen.findByText(/Appointments aren’t put in any of your calendars/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add another calendar" }));
  expect(await screen.findByText(/Connect another calendar account/)).toBeTruthy();
  expect(screen.queryByText(/Outlook/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
  expect(await screen.findByRole("button", { name: "Add another calendar" })).toBeTruthy();
});

test("coming back from a cancelled Google sign-in explains it", async () => {
  serve(calendar);
  open("/calendar?calendar_error=sign_in_cancelled");
  expect(await screen.findByText("The sign-in was cancelled, so nothing was connected.")).toBeTruthy();
});

test("the dashboard counts appointments", async () => {
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, appointments: { waiting: 2, today: 1, next_7_days: 5 } }) });
  open("/");
  expect(await screen.findByText("Held by the assistant on calls")).toBeTruthy();
  expect(screen.getByText("Waiting for your approval").nextElementSibling?.textContent).toBe("2");
});

test("a merged record leads to the one it became", async () => {
  serve({ "GET /customers/p2": () => Response.json({ ...sam, merged_into_id: "p1", contacts: [] }) });
  open("/customers/p2");
  expect((await screen.findByRole("link", { name: "Open the customer it became" })).getAttribute("href")).toBe("/customers/p1");
});

test("messages show what is waiting and what callers left", async () => {
  serve({ "GET /approvals?status=pending": () => Response.json([anApproval]), "GET /calls": () => Response.json([aCall, { ...aCall, id: "k2", summary: { ...aCall.summary, message: null, caller_name: "Lee", reason: "No message here" }, customer_name: "Lee" }]) });
  open("/messages");
  expect(await screen.findByText("Deep clean, next Friday morning.")).toBeTruthy();
  expect(await screen.findByText("A deep clean next Friday.")).toBeTruthy();
  expect(screen.queryByText("No message here")).toBeNull();
});

test("members don't see callers", async () => {
  serve({ "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "member" }] }) });
  open("/calls");
  expect(await screen.findByText(/Only an owner or admin can see callers/)).toBeTruthy();
});

test("the dashboard shows today's calls", async () => {
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, calls: { today: 3, completed: 2, failed: 1, spam: 0, minutes: 7, new_customers: 1, awaiting_decision: 2 } }) });
  open("/");
  expect(await screen.findByText("2 finished, 1 with a technical problem")).toBeTruthy();
  expect(screen.getByText("Phone minutes")).toBeTruthy();
});

// The public home page

const contact = { name: "Example Company", address: "1 Example Street, Springfield", email: "help@example.com" };
const site = { payments: "test", contact, terms_version: "2027-01-01", plans: [
  { key: "essential", name: "Essential", price_cents: 2999, call_minutes: 0, chats: 150, extra_minute_cents: null },
  { key: "professional", name: "Professional", price_cents: 6100, call_minutes: 1100, chats: 200, extra_minute_cents: 35, more_businesses: true },
] };

test("signed-out visitors see the home page, with the stored prices", async () => {
  serve({ ...signedOut, "GET /site": () => Response.json(site) });
  open("/");
  expect(await screen.findByRole("heading", { level: 1, name: /calls get answered/ })).toBeTruthy();
  expect(await screen.findByText("$61.00")).toBeTruthy();
  expect(screen.getByText("1,100 minutes of answered calls")).toBeTruthy();
  expect(screen.getByText("No phone answering")).toBeTruthy();
  expect(screen.getAllByText(/for each extra minute/)).toHaveLength(1);
  expect(screen.getAllByText("Add more businesses, each on its own plan")).toHaveLength(1);
  expect(screen.getByText(/can’t be bought with a real card yet/)).toBeTruthy();
  for (const link of screen.getAllByRole("link", { name: "Create an account" })) expect(link.getAttribute("href")).toBe("/register");
  for (const link of screen.getAllByRole("link", { name: "Sign in" })) expect(link.getAttribute("href")).toBe("/login");
});

test("the home page drops the testing note once real cards work, and promises nothing unbuilt", async () => {
  serve({ ...signedOut, "GET /site": () => Response.json({ ...site, payments: "live" }) });
  open("/");
  expect(await screen.findByText("$61.00")).toBeTruthy();
  expect(screen.queryByText(/still testing/)).toBeNull();
  // Decision B9: none of these exist yet.
  expect(document.body.textContent).not.toMatch(/text messag|SMS|inbox|outbound|calls? your customers|automation|free trial|testimonial|% /i);
});

test("the home page still shows when prices can’t be loaded, and gives none", async () => {
  serve({ ...signedOut, "GET /site": problem(500, "internal_error", "Something went wrong.") });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/"]}><App /></MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByText("Something went wrong.")).toBeTruthy();
  expect(screen.getByRole("heading", { level: 1, name: /calls get answered/ })).toBeTruthy();
  expect(document.getElementById("prices")?.textContent).not.toContain("$");
});

test("signed-out visitors are asked to sign in, then reach the page they wanted", async () => {
  let signedIn = false;
  const fetch = serve({
    "GET /auth/me": () => signedIn ? Response.json(account) : problem(401, "not_signed_in", "")(),
    "POST /auth/login": () => { signedIn = true; return done(); },
  });
  open("/calls");
  await fill({ Email: "owner@example.com", Password: "correct horse battery" }, "Sign in");
  expect(await screen.findByRole("heading", { level: 1, name: "Call History" })).toBeTruthy();
  const login = fetch.mock.calls.find(([url]) => url.endsWith("/auth/login"));
  expect(login?.[1]?.headers).toMatchObject({ "X-Requested-With": "vea" });
});

test("shows why sign-in failed and offers a new confirmation link", async () => {
  serve({
    ...signedOut,
    "POST /auth/login": problem(403, "email_not_verified", "Confirm your email address first."),
    "POST /auth/resend-verification": done,
  });
  open("/login");
  await fill({ Email: "owner@example.com", Password: "correct horse battery" }, "Sign in");
  expect(await screen.findByText("Confirm your email address first.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Send a new confirmation link" }));
  expect(await screen.findByRole("heading", { name: "Check your email" })).toBeTruthy();
});

test("registering leads to the check-your-email page", async () => {
  const fetch = serve({ ...signedOut, "GET /site": () => Response.json(site), "POST /auth/register": done });
  open("/register");
  await agree();
  await fill({ "Your name": "Test Owner", Email: "owner@example.com", Password: "correct horse battery" }, "Create account");
  expect(await screen.findByRole("heading", { name: "Check your email" })).toBeTruthy();
  expect(await screen.findByRole("link", { name: "Open the test outbox" })).toBeTruthy();
  expect(sent(fetch, "POST", "/auth/register")?.body).toMatchObject({ terms_version: "2027-01-01" });
});

test("nobody registers without agreeing to the terms", async () => {
  const fetch = serve({ ...signedOut, "GET /site": () => Response.json(site), "POST /auth/register": done });
  open("/register");
  const box = await screen.findByRole<HTMLInputElement>("checkbox", { name: /I agree/ });
  expect(box.checked).toBe(false);
  await fill({ "Your name": "Test Owner", Email: "owner@example.com", Password: "correct horse battery" }, "Create account");
  expect(sent(fetch, "POST", "/auth/register")).toBeUndefined();
  for (const [name, path] of [["terms", "/terms"], ["refund rules", "/refunds"], ["privacy policy", "/privacy"]] as const) {
    const link = within(box.parentElement as HTMLElement).getByRole("link", { name });
    expect([link.getAttribute("href"), link.getAttribute("target")]).toEqual([path, "_blank"]);
  }
});

test("someone who hasn’t agreed to the terms as they are now does so before going on", async () => {
  let due = true;
  const fetch = serve({
    "GET /auth/me": () => Response.json({ ...account, terms_due: due }),
    "GET /site": () => Response.json(site),
    "POST /auth/agree-to-terms": () => { due = false; return done(); },
  });
  open("/");
  expect(await screen.findByRole("heading", { name: "Our terms" })).toBeTruthy();
  expect(screen.queryByText("Closed now")).toBeNull();
  expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
  fireEvent.click(await screen.findByRole("button", { name: "Continue" }));
  expect(sent(fetch, "POST", "/auth/agree-to-terms")).toBeUndefined();
  fireEvent.click(screen.getByRole("checkbox", { name: /I agree/ }));
  fireEvent.click(screen.getByRole("button", { name: "Continue" }));
  expect(await screen.findByText("Closed now")).toBeTruthy();
  expect(sent(fetch, "POST", "/auth/agree-to-terms")?.body).toEqual({ version: "2027-01-01" });
});

const legal = {
  title: "Privacy policy", version: "2027-01-01", draft: true,
  text: "First **bold** and a [refund link](/refunds), <b>not html</b>.\n\n## A heading\n\n- One\n- Two [bad](https://example.com)\n\n| What | How long |\n|---|---|\n| Backups | 90 days |\n",
};

test("a legal page shows its version, that it is a draft, and its text", async () => {
  serve({ ...signedOut, "GET /site/pages/privacy": () => Response.json(legal) });
  open("/privacy");
  expect(await screen.findByRole("heading", { level: 1, name: "Privacy policy" })).toBeTruthy();
  expect(screen.getByText("Version of January 1, 2027")).toBeTruthy();
  expect(screen.getByText(/This may change before the service opens/)).toBeTruthy();
  expect(screen.getByText("bold").tagName).toBe("STRONG");
  expect(screen.getByRole("link", { name: "refund link" }).getAttribute("href")).toBe("/refunds");
  expect(screen.getByRole("heading", { level: 2, name: "A heading" })).toBeTruthy();
  expect(screen.getAllByRole("listitem")).toHaveLength(2);
  expect(screen.getByRole("columnheader", { name: "How long" })).toBeTruthy();
  expect(screen.getByRole("cell", { name: "90 days" })).toBeTruthy();
  // Only links within the site, and no HTML.
  expect(screen.queryByRole("link", { name: "bad" })).toBeNull();
  expect(document.body.textContent).toContain("<b>not html</b>");
});

test("an approved legal page isn’t called a draft, and is open to someone signed in", async () => {
  serve({ "GET /site/pages/terms": () => Response.json({ ...legal, title: "Terms of service", draft: false }) });
  open("/terms");
  expect(await screen.findByRole("heading", { level: 1, name: "Terms of service" })).toBeTruthy();
  expect(screen.queryByText(/Draft/)).toBeNull();
});

test("the contact page says who runs the site, or that it isn’t set yet", async () => {
  serve({ ...signedOut, "GET /site": () => Response.json(site) });
  open("/contact");
  expect((await screen.findByRole("link", { name: "help@example.com" })).getAttribute("href")).toBe("mailto:help@example.com");
  expect(screen.getByText(/1 Example Street, Springfield/)).toBeTruthy();
  cleanup();
  serve({ ...signedOut, "GET /site": () => Response.json({ ...site, contact: null }) });
  open("/contact");
  expect(await screen.findByText(/haven’t been filled in yet/)).toBeTruthy();
});

test("the home page and the sign-in page link to the terms, privacy, refund and contact pages", async () => {
  serve({ ...signedOut, "GET /site": () => Response.json(site) });
  for (const path of ["/", "/login", "/register"]) {
    open(path);
    const links = within(await screen.findByRole("navigation", { name: "About this site" })).getAllByRole("link");
    expect(links.map((l) => l.getAttribute("href"))).toEqual(["/terms", "/privacy", "/refunds", "/contact"]);
    cleanup();
  }
});

test("a used or incomplete link explains what to do next", async () => {
  serve({ ...signedOut, "POST /auth/reset-password": problem(400, "invalid_link", "") });
  open("/reset-password#a-token-from-an-email");
  await fill({ "New password": "another fine phrase" }, "Change password");
  expect(await screen.findByRole("link", { name: "Request a new link" })).toBeTruthy();
  cleanup();
  open("/verify-email");
  expect(await screen.findByRole("heading", { name: "This link doesn’t work" })).toBeTruthy();
});

test("signing out returns to the sign-in page", async () => {
  serve({ "POST /auth/logout": done });
  open("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Sign out" }));
  await waitFor(() => expect(screen.getByRole("heading", { name: "Sign in" })).toBeTruthy());
  expect(screen.queryByText("owner@example.com")).toBeNull();
});

// Business setup

const profile = {
  display_name: "Example Co", legal_name: null, industry_key: "general", phone: null, email: null, website: null,
  address: {}, timezone: "America/Chicago", description: null, service_areas: [], policies: {}, emergency_procedure: null, call_transcript_days: 90, email_silent_calls: false, briefing_at: null,
  hours: [], closures: [], version: 3,
};
const service = {
  id: "s1", name: "Deep clean", description: null, price_type: "quote_only", price_minor: null, currency: "USD",
  unit_name: null, minimum_minor: null, price_tiers: null, duration_minutes: null, is_quotable: true, active: false,
};
const templates = [{ key: "general", name: "General business", summary: "Common questions.", services: [], questions: ["Where?"], intake_questions: ["What do you need?"], emergency: null, style: null, buffer_minutes: 0, booking_days_ahead: 30 }];

function sent(fetch: ReturnType<typeof serve>, method: string, path: string) {
  const call = fetch.mock.calls.find(([url, init]) => url === `/api/v1${path}` && init?.method === method);
  return call && { headers: call[1]?.headers, body: JSON.parse(String(call[1]?.body)) as unknown };
}

test("someone without a business is asked to create one first", async () => {
  let created = false;
  const fetch = serve({
    "GET /auth/me": () => Response.json(created ? account : { ...account, businesses: [] }),
    "GET /industry-templates": () => Response.json(templates),
    "GET /business-profile": () => Response.json(profile),
    "POST /tenants": () => { created = true; return Response.json({ id: "b1" }, { status: 201 }); },
  });
  open("/");
  await fill({ "Business name": "Example Co", "Time zone": "America/Chicago" }, "Create business");
  expect(await screen.findByRole("heading", { level: 1, name: "Set up your assistant" })).toBeTruthy();
  expect(sent(fetch, "POST", "/tenants")?.body).toEqual({ name: "Example Co", industry_key: "general", timezone: "America/Chicago" });
});

test("a starting point shows what it adds, and what is in use at once", async () => {
  const plumber = { key: "plumbing", name: "Plumber", summary: "Repairs.", services: [{ name: "Leak repair", description: "Fixing." }],
    questions: ["Are you insured?"], intake_questions: ["Is water still running?"], emergency: "An emergency is: a burst pipe.", style: "Don’t guess.", buffer_minutes: 45, booking_days_ahead: 14 };
  serve({ "GET /industry-templates": () => Response.json([...templates, plumber]) });
  open("/new-business");
  expect(await screen.findByText("What do you need?")).toBeTruthy();
  expect(screen.queryByText(/burst pipe/)).toBeNull();
  fireEvent.change(screen.getByLabelText("Starting point"), { target: { value: "plumbing" } });
  expect(screen.getByText(/1 suggested services? and 1 common questions?, all switched off/)).toBeTruthy();
  expect(screen.getByText("Is water still running?")).toBeTruthy();
  expect(screen.getByText(/a burst pipe/)).toBeTruthy();
  expect(screen.getByText(/told: “Don’t guess.”/)).toBeTruthy();
  expect(screen.getByText(/up to 14 days ahead, with 45 minutes kept free/)).toBeTruthy();
  expect(screen.queryByText("What do you need?")).toBeNull();
});

test("the demo business is offered once and always marked", async () => {
  let added = false;
  const fetch = serve({
    "GET /auth/me": () => Response.json(added ? { ...account, businesses: [{ ...account.businesses[0], is_demo: true }] } : { ...account, businesses: [] }),
    "GET /industry-templates": () => Response.json(templates),
    "POST /tenants/demo": () => { added = true; return Response.json({ id: "b1" }, { status: 201 }); },
  });
  open("/new-business");
  fireEvent.click(await screen.findByRole("button", { name: "Add the demo business" }));
  expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
  expect(screen.getByText(/are made up/)).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => url === "/api/v1/tenants/demo")).toBe(true);
  cleanup();
  open("/new-business");
  expect(await screen.findByRole("heading", { name: "Add a business" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Add the demo business" })).toBeNull();
});

test("an owner whose plan covers one business is told which plans allow more", async () => {
  serve({
    "GET /industry-templates": () => Response.json(templates),
    "GET /tenants/may-add": () => Response.json({ allowed: false, plans: ["Executive", "Premier"] }),
  });
  open("/new-business");
  expect(await screen.findByText(/comes with the Executive and Premier plans/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "See plans" }).getAttribute("href")).toBe("/billing");
  expect(screen.queryByLabelText("Business name")).toBeNull();
  expect(screen.getByRole("button", { name: "Add the demo business" })).toBeTruthy();
});

test("a price is sent in cents for the selected business", async () => {
  const fetch = serve({
    "GET /services": () => Response.json([service]),
    "PATCH /services/s1": () => Response.json(service),
  });
  open("/knowledge");
  expect(await screen.findByText("Quote only · no length, so no appointment times")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit Deep clean" }));
  await fill({ Pricing: "fixed", "Price in US dollars": "ask me" }, "Save changes");
  expect(await screen.findByText(/Enter a price such as/)).toBeTruthy();
  expect(sent(fetch, "PATCH", "/services/s1")).toBeUndefined();
  await fill({ "Price in US dollars": "1,219.9" }, "Save changes");
  await waitFor(() => expect(sent(fetch, "PATCH", "/services/s1")).toMatchObject({
    headers: { "X-Tenant-Id": "b1" }, body: { price_type: "fixed", price_minor: 121990 },
  }));
});

test("a size-based price is sent as a rate or as rising bands", async () => {
  const fetch = serve({
    "GET /services": () => Response.json([service]),
    "PATCH /services/s1": () => Response.json(service),
  });
  open("/knowledge");
  fireEvent.click(await screen.findByRole("button", { name: "Edit Deep clean" }));
  await fill({ Pricing: "per_unit", "Rate per unit in US dollars": "0.20", "What you count": "sq ft", "Minimum charge in US dollars (optional)": "150" }, "Save changes");
  await waitFor(() => expect(sent(fetch, "PATCH", "/services/s1")?.body).toMatchObject({
    price_type: "per_unit", price_minor: 20, unit_name: "sq ft", minimum_minor: 15000, price_tiers: null,
  }));
});

test("price bands are read in order, and a bad one is refused before sending", async () => {
  const fetch = serve({
    "GET /services": () => Response.json([service]),
    "PATCH /services/s1": () => Response.json(service),
  });
  open("/knowledge");
  fireEvent.click(await screen.findByRole("button", { name: "Edit Deep clean" }));
  await fill({ Pricing: "tiered", "What you count": "sq ft", "Band 1: up to": "1000", "Band 2: up to": "2000" }, "Add a band");
  const [first, second, third] = screen.getAllByLabelText("Price in US dollars");
  if (!first || !second || !third) throw new Error("three bands expected");
  fireEvent.click(screen.getByRole("button", { name: "Remove the last band" }));
  fireEvent.change(first, { target: { value: "225" } });
  fireEvent.change(second, { target: { value: "ask me" } });
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(await screen.findByText(/Give band 2 a whole-number size and a price/)).toBeTruthy();
  expect(sent(fetch, "PATCH", "/services/s1")).toBeUndefined();
  fireEvent.change(second, { target: { value: "350" } });
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(sent(fetch, "PATCH", "/services/s1")?.body).toMatchObject({
    price_type: "tiered", price_minor: null, unit_name: "sq ft",
    price_tiers: [{ up_to: 1000, price_minor: 22500 }, { up_to: 2000, price_minor: 35000 }],
  }));
});

test("prices per unit and by size read plainly", () => {
  const base = { currency: "USD", minimum_minor: null, price_tiers: null, unit_name: "sq ft" } as const;
  expect(formatPrice({ ...base, price_type: "per_unit", price_minor: 20, minimum_minor: 15000 })).toBe("$0.20 per sq ft, minimum $150.00");
  expect(formatPrice({ ...base, price_type: "tiered", price_minor: null, price_tiers: [{ up_to: 1000, price_minor: 22500 }, { up_to: 2000, price_minor: 35000 }] }))
    .toBe("up to 1,000 sq ft: $225.00 · up to 2,000 sq ft: $350.00");
});

test("prices are read exactly or not at all", () => {
  expect(["120", "$120.50", "0.29", "1,000", " 19.9 "].map(parsePrice)).toEqual([12000, 12050, 29, 100000, 1990]);
  expect(["", "free", "-5", "1.234", "1,00", "1e3", "12,5"].map(parsePrice)).toEqual(Array(7).fill(undefined));
});

test("members see hours but cannot edit them", async () => {
  serve({
    "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "member" }] }),
    "GET /business-profile": () => Response.json(profile),
  });
  open("/settings/hours");
  expect(await screen.findByText(/Only an owner or admin/)).toBeTruthy();
  expect(screen.getAllByText("Closed")).toHaveLength(7);
  expect(screen.queryByRole("button", { name: /Add|Save/ })).toBeNull();
});

test("business details point to where prices are kept", async () => {
  const profile = {
    version: 1, display_name: "Example Co", legal_name: null, industry_key: "general", description: null, phone: null,
    email: null, website: null, address: {}, timezone: "America/Chicago", service_areas: [], policies: {}, emergency_procedure: null, call_transcript_days: 90, email_silent_calls: false, briefing_at: null,
  };
  serve({
    "GET /business-profile": () => Response.json(profile),
    "GET /industry-templates": () => Response.json([{ key: "general", name: "General business" }]),
    "GET /services": () => Response.json([]),
  });
  open("/settings/business");
  fireEvent.click(await screen.findByRole("link", { name: "Services and prices" }));
  expect(await screen.findByRole("button", { name: "Add a service" })).toBeTruthy();
});

test("emails about silent calls are off unless the owner turns them on", async () => {
  const details = {
    version: 1, display_name: "Example Co", legal_name: null, industry_key: "general", description: null, phone: null,
    email: null, website: null, address: {}, timezone: "America/Chicago", service_areas: [], policies: {}, emergency_procedure: null, call_transcript_days: 90, email_silent_calls: false, briefing_at: null,
  };
  const fetch = serve({
    "GET /business-profile": () => Response.json(details),
    "PATCH /business-profile": () => Response.json({ ...details, email_silent_calls: true, version: 2 }),
    "GET /industry-templates": () => Response.json([{ key: "general", name: "General business" }]),
  });
  open("/settings/business");
  const box = await screen.findByRole("checkbox", { name: "Email me about calls where the caller said nothing" });
  expect((box as HTMLInputElement).checked).toBe(false);
  expect(screen.getByText("Hang-ups and silent calls are always in Call history.")).toBeTruthy();
  fireEvent.click(box);
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(sent(fetch, "PATCH", "/business-profile")?.body).toMatchObject({ version: 1, email_silent_calls: true }));
});

const nothing = { entries: [], total: 0 };
const quietDay = {
  day: "2027-01-06", appointments: nothing, overdue: nothing, due_today: nothing,
  calls: 0, messages: 0, new_customers: 0, silent: 0, spam: 0, held: 0, requests: 0, quotes: 0, orders: 0, calls_to_approve: 0,
};

test("the dashboard opens with the morning briefing", async () => {
  const briefing = {
    ...quietDay, calls: 3, messages: 1, spam: 2, held: 1, requests: 2,
    appointments: { entries: [{ when: "10:00 AM", title: "Deep clean", customer: "Dana Reyes" }], total: 1 },
    overdue: { entries: [{ when: "was due Tue Jan 5, 7:00 AM", title: "Order supplies", customer: null }], total: 4 },
  };
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, briefing }), "GET /business-profile": () => Response.json(profile) });
  open("/");
  const part = await screen.findByRole("region", { name: "Morning briefing" });
  for (const said of ["Wednesday, January 6", "10:00 AM: Deep clean (Dana Reyes)", "Order supplies", "Overdue", "and 3 more", "1 caller left a message", "2 screened as spam"])
    expect(part.textContent).toContain(said);
  expect(part.textContent).not.toContain("Due today");
  const link = (name: string) => screen.getByRole("link", { name }).getAttribute("href");
  expect([link("1 appointment time held for a caller"), link("2 requests from calls"), link("3 calls")]).toEqual(["/calendar", "/messages", "/calls"]);
  expect(part.compareDocumentPosition(screen.getByText("Opening hours")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy(); // at the top
});

test("a quiet day says so, and a member without a briefing sees none", async () => {
  let briefing: typeof quietDay | null = quietDay;
  serve({ "GET /dashboard/summary": () => Response.json({ ...summary, briefing }), "GET /business-profile": () => Response.json(profile) });
  open("/");
  for (const said of ["No confirmed appointments today.", "No tasks are due today or overdue.", "Nothing is waiting for your decision.", "No calls in the last 24 hours."])
    expect(await screen.findByText(said)).toBeTruthy();
  cleanup();
  briefing = null;
  open("/");
  expect(await screen.findByText("Opening hours")).toBeTruthy();
  expect(screen.queryByText("Morning briefing")).toBeNull();
});

test("the briefing email is off until a time is chosen on the dashboard, and can be turned off again", async () => {
  let details = { ...profile, version: 1, briefing_at: null as string | null };
  const bodies: unknown[] = [];
  const fetch = serve({
    "GET /dashboard/summary": () => Response.json({ ...summary, briefing: quietDay }),
    "GET /business-profile": () => Response.json(details),
    "PATCH /business-profile": () => {
      const body = JSON.parse(String(fetch.mock.lastCall?.[1]?.body)) as { version: number; briefing_at: string | null };
      bodies.push(body);
      details = { ...details, briefing_at: body.briefing_at, version: body.version + 1 };
      return Response.json(details);
    },
  });
  open("/");
  const choice = (await screen.findByLabelText("Email this to the owners every day at")) as HTMLSelectElement;
  await waitFor(() => expect(choice.disabled).toBe(false));
  const labels = Array.from(choice.options, (o) => o.label);
  expect([choice.value, labels.length, labels[0], labels[1], labels[17]]).toEqual(["", 18, "Off", "4:00 AM", "12:00 PM"]);
  fireEvent.change(choice, { target: { value: "07:00:00" } });
  expect(await screen.findByText("Saved")).toBeTruthy();
  expect(choice.value).toBe("07:00:00");
  fireEvent.change(choice, { target: { value: "" } });
  await waitFor(() => expect(bodies).toEqual([{ version: 1, briefing_at: "07:00:00" }, { version: 2, briefing_at: null }]));
  await waitFor(() => expect(choice.disabled).toBe(false));
  expect(choice.value).toBe("");
});

test("a briefing time that could not be saved goes back and says why", async () => {
  serve({
    "GET /dashboard/summary": () => Response.json({ ...summary, briefing: quietDay }),
    "GET /business-profile": () => Response.json(profile),
    "PATCH /business-profile": problem(409, "changed_elsewhere", "Someone else saved changes first."),
  });
  open("/");
  const choice = (await screen.findByLabelText("Email this to the owners every day at")) as HTMLSelectElement;
  await waitFor(() => expect(choice.disabled).toBe(false));
  fireEvent.change(choice, { target: { value: "07:00:00" } });
  expect(await screen.findByText("Someone else saved changes first.")).toBeTruthy();
  await waitFor(() => expect([choice.disabled, choice.value]).toEqual([false, ""]));
  expect(screen.queryByText("Saved")).toBeNull();
});

test("hours are saved against the version that was opened", async () => {
  const fetch = serve({
    "GET /business-profile": () => Response.json(profile),
    "PATCH /business-profile": problem(409, "changed_elsewhere", "Someone else saved changes first."),
  });
  open("/settings/hours");
  fireEvent.click(await screen.findByRole("button", { name: "Add Monday hours" }));
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(await screen.findByText("Someone else saved changes first.")).toBeTruthy();
  expect(sent(fetch, "PATCH", "/business-profile")?.body).toEqual({
    version: 3, hours: [{ weekday: 0, opens_at: "09:00", closes_at: "17:00" }], closures: [],
  });
});

// Assistant

const assistant = {
  name: "Ava", personality: "friendly", language: "en-US", communication_style: null, greeting: "Hi!",
  difficult_customer_instructions: null, intake_questions: [], voice_gender: "female", voice_accent: "british", speaking_rate: 1,
  opening: "This is Ava, an AI assistant. Hi!", version: 4,
};

test("switching language drops an accent that language doesn’t have", async () => {
  const fetch = serve({
    "GET /assistant": () => Response.json(assistant),
    "PATCH /assistant": () => Response.json({ ...assistant, language: "es-US", voice_accent: null, opening: "Le atiende Ava.", version: 5 }),
  });
  open("/assistant");
  expect(await screen.findByText("This is Ava, an AI assistant. Hi!")).toBeTruthy();
  await fill({ Language: "es-US" }, "Save changes");
  expect(await screen.findByText("Le atiende Ava.")).toBeTruthy();
  expect(screen.getByText("Saved")).toBeTruthy();
  expect(sent(fetch, "PATCH", "/assistant")?.body).toMatchObject({ version: 4, language: "es-US", voice_accent: null, speaking_rate: 1 });
});

test("a permission offers only the choices its risk allows", async () => {
  const permissions = [
    { key: "search_faqs", label: "Use your answers", risk: "read", mode: "allow", modes: ["allow", "deny"] },
    { key: "book", label: "Accept bookings", risk: "commitment", mode: "ask", modes: ["ask", "deny"] },
  ];
  const fetch = serve({
    "GET /assistant/permissions": () => Response.json(permissions),
    "PUT /assistant/permissions": () => Response.json([{ ...permissions[0], mode: "deny" }, permissions[1]]),
  });
  open("/assistant/permissions");
  const booking = await screen.findByLabelText<HTMLSelectElement>("Accept bookings");
  expect([...booking.options].map((o) => o.text)).toEqual(["Ask me first", "Never"]);
  fireEvent.change(screen.getByLabelText("Use your answers"), { target: { value: "deny" } });
  expect(await screen.findByText("Saved")).toBeTruthy();
  expect(sent(fetch, "PUT", "/assistant/permissions")?.body).toEqual({ permissions: { search_faqs: "deny", book: "ask" } });
});

test("only the owner sees permissions", async () => {
  serve({ "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) });
  open("/assistant/permissions");
  expect(await screen.findByText(/Only the owner can see/)).toBeTruthy();
});

// Calls

const rules = {
  transfer_number: null, transfer_when: "never", after_hours: "answer", screen_spam: true, blocked_numbers: [],
  own_number: null, forwarding: "none", version: 0,
};
const callSettings = {
  "GET /phone-numbers": () => Response.json([]), "GET /answering-rules": () => Response.json(rules),
};

test("answering rules are saved as the owner set them", async () => {
  const fetch = serve({
    "GET /phone-numbers": () => Response.json([]),
    "GET /phone-numbers/offer": () => Response.json({ standing: "off", failed: false, pretend: false }),
    "GET /answering-rules": () => Response.json(rules),
    "PATCH /answering-rules": () => Response.json({ ...rules, transfer_number: "+12025550123", transfer_when: "open_hours", version: 1 }),
  });
  open("/settings/calls");
  expect(await screen.findByText(/No number is connected yet/)).toBeTruthy();
  fireEvent.change(await screen.findByLabelText("Blocked numbers"), { target: { value: " +13125550100 \n\n" } });
  fireEvent.click(screen.getByLabelText(/End recorded messages/));
  await fill({ "Your phone number": "(202) 555-0123", "Put callers through": "open_hours" }, "Save changes");
  expect(await screen.findByText("Saved")).toBeTruthy();
  expect(sent(fetch, "PATCH", "/answering-rules")?.body).toEqual({
    version: 0, transfer_number: "(202) 555-0123", transfer_when: "open_hours", after_hours: "answer",
    screen_spam: false, blocked_numbers: ["+13125550100"],
  });
});

test("callers can be put through only for an emergency", async () => {
  const fetch = serve({
    ...callSettings,
    "PATCH /answering-rules": () => Response.json({ ...rules, transfer_number: "+12025550123", transfer_when: "emergency", version: 1 }),
  });
  open("/settings/calls");
  expect(await screen.findByRole("option", { name: "For an emergency, at any time" })).toBeTruthy();
  await fill({ "Your phone number": "(202) 555-0123", "Put callers through": "emergency" }, "Save changes");
  expect(await screen.findByText("Saved")).toBeTruthy();
  expect(sent(fetch, "PATCH", "/answering-rules")?.body).toMatchObject({ transfer_when: "emergency" });
  expect(screen.getByLabelText<HTMLSelectElement>("Put callers through").value).toBe("emergency");
});

test("the connected number is shown", async () => {
  serve({
    "GET /phone-numbers": () => Response.json([{ e164: "+13125550100", label: "Main line", connected_at: "2027-01-01T00:00:00Z" }]),
    "GET /answering-rules": () => Response.json(rules),
  });
  open("/settings/calls");
  expect(await screen.findByText("+13125550100")).toBeTruthy();
  expect(screen.queryByText(/No number is connected yet/)).toBeNull();
  expect(screen.getByText(account.businesses[0]?.id ?? "none")).toBeTruthy();
});

const appNumber = [{ e164: "+13125550100", label: null, connected_at: "2027-01-01T00:00:00Z" }];

test("an existing number is forwarded, with the codes for the assistant's number", async () => {
  const fetch = serve({
    "GET /phone-numbers": () => Response.json(appNumber),
    "GET /answering-rules": () => Response.json(rules),
    "GET /calls": () => Response.json([]),
    "PATCH /answering-rules": () => Response.json({ ...rules, own_number: "+13125550142", forwarding: "unanswered", version: 1 }),
  });
  open("/receptionist");
  expect(await screen.findByText("Use your existing number")).toBeTruthy();
  expect(screen.getByText("No calls yet.")).toBeTruthy();
  expect(screen.queryByText(/Turn on forwarding/)).toBeNull();
  fireEvent.change(screen.getByLabelText("Your existing business number"), { target: { value: "(312) 555-0142" } });
  fireEvent.click(screen.getByRole("radio", { name: /Only calls I don’t answer/ }));
  expect(screen.getByText("**004*3125550100#")).toBeTruthy();
  expect(screen.getByText("*713125550100")).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: /Every call/ }));
  expect(screen.getByText("**21*3125550100#")).toBeTruthy();
  expect(screen.getByText("*723125550100")).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: /Only calls I don’t answer/ }));
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  await waitFor(() => expect(sent(fetch, "PATCH", "/answering-rules")?.body)
    .toEqual({ version: 0, own_number: "(312) 555-0142", forwarding: "unanswered" }));
});

test("forwarding every call warns when transfers would ring the same number", async () => {
  serve({
    "GET /phone-numbers": () => Response.json(appNumber),
    "GET /answering-rules": () => Response.json({ ...rules, transfer_number: "+13125550142", transfer_when: "always" }),
    "GET /calls": () => Response.json([]),
  });
  open("/receptionist");
  fireEvent.change(await screen.findByLabelText("Your existing business number"), { target: { value: "312-555-0142" } });
  fireEvent.click(screen.getByRole("radio", { name: /Only calls I don’t answer/ }));
  expect(screen.getByText(/If you miss one, your phone company sends it back/)).toBeTruthy();
  fireEvent.click(screen.getByRole("radio", { name: /Every call/ }));
  expect(screen.getByText(/would come straight back to your assistant/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Your existing business number"), { target: { value: "312-555-0199" } });
  expect(screen.queryByText(/would come straight back to your assistant/)).toBeNull();
});

test("without the assistant's number, forwarding waits for it", async () => {
  serve({ "GET /phone-numbers": () => Response.json([]), "GET /answering-rules": () => Response.json(rules) });
  open("/receptionist");
  expect(await screen.findByText(/Once your assistant’s number is connected/)).toBeTruthy();
});

test("the owner turns on their own line with a phone and PIN, then off", async () => {
  let line = { phone: null as string | null, locked: false, wrong_tries: 0 };
  const fetch = serve({
    ...callSettings,
    "GET /owner-line": () => Response.json(line),
    "PUT /owner-line": () => Response.json(line = { ...line, phone: "+12025550123" }),
    "DELETE /owner-line": () => { line = { ...line, phone: null }; return new Response(null, { status: 204 }); },
  });
  open("/settings/calls");
  expect(await screen.findByText(/Off. Set a phone and PIN/)).toBeTruthy();
  const pin = screen.getByLabelText<HTMLInputElement>("PIN");
  expect(pin.type).toBe("password");
  fireEvent.change(screen.getByLabelText("The phone you’ll call from"), { target: { value: "(202) 555-0123" } });
  fireEvent.change(pin, { target: { value: "482915" } });
  fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
  expect(await screen.findByText("+12025550123")).toBeTruthy();
  expect(sent(fetch, "PUT", "/owner-line")?.body).toEqual({ phone: "(202) 555-0123", pin: "482915" });
  expect(screen.getByLabelText<HTMLInputElement>("New PIN").value).toBe("");
  fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
  expect(await screen.findByText(/Off. Set a phone and PIN/)).toBeTruthy();
});

test("a locked owner line says how to open it", async () => {
  serve({ ...callSettings, "GET /owner-line": () => Response.json({ phone: "+12025550123", locked: true, wrong_tries: 5 }) });
  open("/settings/calls");
  expect(await screen.findByText(/Locked after five wrong PINs/)).toBeTruthy();
});

test("only the owner sees the answering rules", async () => {
  serve({ "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) });
  open("/settings/calls");
  expect(await screen.findByText(/Only the owner can see and change how calls/)).toBeTruthy();
});

// Conversation

const events = (...parts: [string, object][]): Answer => () =>
  new Response(parts.map(([name, data]) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`).join(""),
    { headers: { "content-type": "text/event-stream" } });
const chat = {
  "GET /assistant": () => Response.json(assistant),
  "GET /conversations": () => Response.json([]),
  "POST /conversations": () => Response.json({ id: "c1", title: null, updated_at: "2027-01-01T00:00:00Z" }, { status: 201 }),
  "GET /conversations/c1/messages": () => Response.json([]),
};

async function say(text: string) {
  const box = await screen.findByLabelText<HTMLTextAreaElement>("Your message");
  fireEvent.change(box, { target: { value: text } });
  fireEvent.keyDown(box, { key: "Enter" });
  return box;
}

test("bold marks in a reply show as bold, and other asterisks stay", async () => {
  serve({
    ...chat,
    "POST /conversations/c1/messages": events(
      ["message.start", {}], ["text.delta", { text: "- **Deep clean:** from $220\n- 2 ** 3 and 5*4" }], ["message.end", { cut_short: false }],
    ),
  });
  open("/assistant/chat");
  await say("**How much?**");
  expect((await screen.findByText("Deep clean:")).tagName).toBe("STRONG");
  expect(screen.getByText(/2 \*\* 3 and 5\*4/)).toBeTruthy();
  expect(screen.getByText("**How much?**")).toBeTruthy(); // what the person typed is left alone
});

test("a streamed reply shows its text and what was looked up", async () => {
  const fetch = serve({
    ...chat,
    "POST /conversations/c1/messages": events(
      ["message.start", {}], ["text.delta", { text: "Let me check." }], ["text.withdrawn", {}], ["tool.started", { label: "Share prices" }], ["tool.finished", { label: "Share prices" }],
      ["text.delta", { text: "It is " }], ["text.delta", { text: "$120." }], ["message.end", { cut_short: false }],
    ),
  });
  open("/assistant/chat");
  const box = await say("How much?");
  expect(await screen.findByText("It is $120.")).toBeTruthy();
  expect(screen.getByText("Looked up with: Share prices")).toBeTruthy();
  expect(screen.getAllByText("How much?")).toHaveLength(1);
  expect(box.value).toBe("");
  expect(screen.queryByText(/Practice mode/)).toBeNull();
  expect(sent(fetch, "POST", "/conversations/c1/messages")).toMatchObject({
    headers: { "X-Tenant-Id": "b1", "X-Requested-With": "vea" }, body: { text: "How much?" },
  });
});

test.each([
  ["a reported problem", events(["text.delta", { text: "Well" }], ["error", { code: "spending_limit", detail: "Reached today’s limit." }]), "Reached today’s limit."],
  ["a refused request", problem(409, "reply_in_progress", "Wait for the current reply."), "Wait for the current reply."],
  ["a lost connection", events(["text.delta", { text: "Well" }]), /connection was lost/],
])("after %s the question can be sent again", async (_, answer, message) => {
  serve({ ...chat, "POST /conversations/c1/messages": answer });
  open("/assistant/chat");
  const box = await say("How much?");
  expect(await screen.findByText(message)).toBeTruthy();
  expect(screen.queryByText("Well")).toBeNull();
  await waitFor(() => expect(box.value).toBe("How much?"));
});

test("practice replies are announced as such", async () => {
  serve({ ...chat, "GET /health/ready": () => Response.json({ ...ready, mocked_providers: ["llm"] }) });
  open("/assistant/chat");
  expect(await screen.findByText(/not from Claude/)).toBeTruthy();
});

test("has every section, each with its own path", () => {
  expect(new Set(allSections.map((s) => s.path)).size).toBe(21);
});

const handbook = {
  id: "k1", title: "Customer guide", filename: "customer-guide.pdf", content_type: "application/pdf", size_bytes: 52_000,
  page_count: 3, character_count: 4000, chunk_count: 6, active: true, created_at: "2026-12-15T12:00:00Z", updated_at: "2026-12-15T12:00:00Z",
};

test("documents are uploaded as base64, switched off, and searched as the assistant would", async () => {
  const fetch = serve({
    "GET /knowledge/documents": () => Response.json([handbook]),
    "POST /knowledge/documents": () => Response.json({ ...handbook, id: "k2", title: "notes", chunk_count: 1 }, { status: 201 }),
    "PATCH /knowledge/documents/k1": () => Response.json({ ...handbook, active: false }),
    "GET /knowledge/search*": () => Response.json([{ document_id: "k1", title: "Customer guide", page: 2, text: "Granite is cleaned with a stone cleaner." }]),
  });
  open("/documents");
  expect(await screen.findByText("Customer guide")).toBeTruthy();
  expect(screen.getByText(/PDF · 3 pages · 52 KB · 6 passages/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open" }).getAttribute("href")).toBe("/api/v1/knowledge/documents/k1/file?business=b1");

  const big = new File(["x"], "big.pdf", { type: "application/pdf" });
  Object.defineProperty(big, "size", { value: 10_000_001 });
  fireEvent.change(screen.getByLabelText("Choose a file"), { target: { files: [big] } });
  expect(await screen.findByText("Files can be up to 10 MB.")).toBeTruthy();
  expect(sent(fetch, "POST", "/knowledge/documents")).toBeUndefined();

  fireEvent.change(screen.getByLabelText("Choose a file"), { target: { files: [new File(["Hi there"], "notes.txt", { type: "text/plain" })] } });
  expect(await screen.findByText("Added “notes”: 1 passage read.")).toBeTruthy();
  expect(sent(fetch, "POST", "/knowledge/documents")?.body).toEqual({ filename: "notes.txt", data: btoa("Hi there") });

  fireEvent.click(screen.getByLabelText("The assistant answers from this"));
  await waitFor(() => expect(sent(fetch, "PATCH", "/knowledge/documents/k1")?.body).toEqual({ active: false }));

  await fill({ "A question a customer might ask": "granite counters?" }, "Search");
  expect(await screen.findByText("Customer guide, page 2")).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => url === "/api/v1/knowledge/search?q=granite%20counters%3F")).toBe(true);
});

const operator = { ...account, site_operator: true };
const adminPlans = [
  { key: "essential", name: "Essential", price_cents: 2999, call_minutes: 0, chats: 150, extra_minute_cents: null, daily_ai_limit_micros: 1_000_000 },
  { key: "professional", name: "Professional", price_cents: 5999, call_minutes: 100, chats: 200, extra_minute_cents: 35, daily_ai_limit_micros: 2_000_000, newsletter_emails: 1000, zapier: true },
];
const listed = { id: "b7", name: "Harbor Co", status: "active", is_demo: false, created_at: "2027-01-02T00:00:00Z", plan_key: "professional", plan_status: "active", pays: false, period_starts_at: "2027-01-02T00:00:00Z", call_minutes: 12, chats: 30, month_cost_micros: 1_500_000 };
const board = { businesses: [listed, { ...listed, id: "b8", name: "Practice", is_demo: true, plan_key: null, plan_status: null }], payments: "off", plans: adminPlans, spent_today_micros: 0, daily_limit_micros: 5_000_000, newsletter_tracking: true };
const unlocked = {
  "GET /auth/me": () => Response.json(operator),
  "GET /platform-admin/lock": () => Response.json({ unlocked_until: "2027-01-05T00:00:00Z" }),
  "GET /platform-admin/businesses": () => Response.json(board),
};

test("the admin page doesn’t exist for anyone but the operator", async () => {
  const fetch = serve({});
  open("/admin");
  expect(await screen.findByRole("heading", { name: "Page not found" })).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => url.includes("platform-admin"))).toBe(false);
});

test("the admin page opens with a password and code, and shows why it didn’t", async () => {
  let right = false;
  const fetch = serve({
    ...unlocked,
    "GET /platform-admin/lock": () => Response.json({ unlocked_until: null }),
    "POST /platform-admin/unlock": () => right ? Response.json({ unlocked_until: "2027-01-05T00:00:00Z" }) : problem(403, "wrong_password_or_code", "The password or code is wrong, or the code was used.")(),
  });
  open("/admin");
  await fill({ Password: "secret words", "6-digit code": "123 456" }, "Open the admin page");
  expect(await screen.findByText(/The password or code is wrong/)).toBeTruthy();
  right = true;
  fireEvent.click(screen.getByRole("button", { name: "Open the admin page" }));
  expect(await screen.findByRole("button", { name: "Harbor Co" })).toBeTruthy();
  const sent = fetch.mock.calls.filter(([url]) => url.endsWith("/unlock")).at(-1)?.[1]?.body;
  expect(sent).toBe(JSON.stringify({ password: "secret words", code: "123456" }));
});

test("the admin list counts demos apart, and a business opens only with a reason", async () => {
  const fetch = serve({
    ...unlocked,
    "POST /platform-admin/businesses/b7/view": () => Response.json({
      ...listed, plan: adminPlans[1], usage: { starts_at: "2027-01-02T00:00:00Z", ends_at: "2027-02-02T00:00:00Z", call_minutes: 12, chats: 30 },
      owners: [{ full_name: "Pat Doe", email: "pat@example.com" }], numbers: ["0100"], costs: [], changes: [],
    }),
  });
  open("/admin");
  expect(await screen.findByText("1 demo not counted")).toBeTruthy();
  expect(screen.getByText("12 of 100")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Harbor Co" }));
  expect(screen.queryByText(/pat@example.com/)).toBeNull();
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/view"))).toBe(false);
  await fill({ Reason: "Asked about a bill" }, "Continue");
  expect(await screen.findByText(/pat@example.com/)).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Plan"), { target: { value: "essential" } });
  expect(screen.getByText(/Callers will be asked to leave a message/)).toBeTruthy();
});

test("the operator suspends a business with a reason of its own, and reinstates it", async () => {
  let since: string | null = null;
  const fetch = serve({
    ...unlocked,
    "GET /platform-admin/businesses": () => Response.json({ ...board, businesses: [{ ...listed, status: since ? "suspended" : "active" }] }),
    "POST /platform-admin/businesses/b7/view": () => Response.json({
      ...listed, plan: adminPlans[1], usage: { starts_at: "2027-01-02T00:00:00Z", ends_at: "2027-02-02T00:00:00Z", call_minutes: 12, chats: 30 },
      owners: [], numbers: [], costs: [], changes: [], suspended_at: since, erase_after: null,
    }),
    "POST /platform-admin/businesses/b7/suspend": () => { since = "2027-01-03T00:00:00Z"; return done(); },
    "POST /platform-admin/businesses/b7/reinstate": () => { since = null; return done(); },
  });
  open("/admin");
  fireEvent.click(await screen.findByRole("button", { name: "Harbor Co" }));
  await fill({ Reason: "Asked about a bill" }, "Continue");
  fireEvent.click(await screen.findByRole("button", { name: "Suspend" }));
  expect(screen.getByLabelText<HTMLInputElement>("Why it is being suspended").value).toBe("");
  await fill({ "Why it is being suspended": "Sends spam" }, "Suspend now");
  expect(await screen.findByText("Suspended since Jan 3, 2027")).toBeTruthy();
  expect(fetch.mock.calls.find(([url]) => url.endsWith("/suspend"))?.[1]?.body).toBe(JSON.stringify({ reason: "Sends spam" }));
  fireEvent.click(screen.getByRole("button", { name: "Reinstate" }));
  await fill({ "Why it may work again": "They stopped" }, "Reinstate now");
  expect(await screen.findByRole("heading", { name: "Suspend this business" })).toBeTruthy();
});

test("the operator can't change a plan that is paid for", async () => {
  const pays = { ...listed, pays: true };
  serve({
    ...unlocked,
    "GET /platform-admin/businesses": () => Response.json({ ...board, businesses: [pays, { ...pays, id: "b9", name: "Gone Co", plan_status: "ended" }], payments: "test" }),
    "POST /platform-admin/businesses/b7/view": () => Response.json({
      ...pays, plan: adminPlans[1], usage: { starts_at: "2027-01-02T00:00:00Z", ends_at: "2027-02-02T00:00:00Z", call_minutes: 12, chats: 30 },
      owners: [], numbers: [], costs: [], changes: [{ action: "phone_number.move", reason: "New address", at: "2027-01-03T00:00:00Z" }],
    }),
  });
  open("/admin");
  expect((await screen.findByText("Paying")).parentElement?.textContent).toMatch(/^Paying1.*Test mode: no real money/);
  expect(screen.getByText("Ended")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Harbor Co" }));
  await fill({ Reason: "Asked about a bill" }, "Continue");
  expect(await screen.findByText(/pays for its Professional plan, so only its owner can change/)).toBeTruthy();
  expect(screen.getByText("Phone number moved to a new web address")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Change plan" })).toBeNull();
});

test("the operator sees a pause and lifts it with a reason", async () => {
  const fetch = serve({
    ...unlocked,
    "GET /platform-admin/businesses": () => Response.json({ ...board, businesses: [{ ...listed, newsletters_paused: true }], newsletter_tracking: false }),
    "POST /platform-admin/businesses/b7/view": () => Response.json({
      ...listed, plan: adminPlans[1], usage: { starts_at: "2027-01-02T00:00:00Z", ends_at: "2027-02-02T00:00:00Z", call_minutes: 12, chats: 30 },
      owners: [], numbers: [], costs: [], changes: [], newsletter_pause: { reason: "complaints", emails: 200, harmed: 3, created_at: "2027-01-03T00:00:00Z" },
    }),
    "POST /platform-admin/businesses/b7/resume-newsletters": () => new Response(null, { status: 204 }),
  });
  open("/admin");
  expect(await screen.findByText("Newsletters paused")).toBeTruthy();
  expect(screen.getByText(/aren’t being reported to this site yet/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Harbor Co" }));
  await fill({ Reason: "Asked about a pause" }, "Continue");
  expect(await screen.findByText(/3 of 200 emails were marked as spam/)).toBeTruthy();
  await fill({ "Why it’s safe to turn them back on": "They removed the old list" }, "Turn newsletters back on");
  await waitFor(() => {
    const call = fetch.mock.calls.find(([url]) => url.endsWith("/resume-newsletters"));
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ reason: "They removed the old list" });
  });
});

test("editing a plan sends whole cents, and no extra-minute price without call minutes", async () => {
  const fetch = serve({ ...unlocked, "PUT /platform-admin/plans/professional": done });
  open("/admin");
  fireEvent.click(await screen.findByRole("button", { name: "Plans" }));
  fireEvent.click(screen.getByRole("button", { name: "Edit Professional" }));
  await fill({ "Price a month, in US dollars": "59.9.9", "Reason for the change": "New prices" }, "Save plan");
  expect(await screen.findByText("Enter amounts like 59.99.")).toBeTruthy();
  fireEvent.click(screen.getByLabelText("Automations"));
  fireEvent.click(screen.getByLabelText("Zapier"));
  await fill({ "Price a month, in US dollars": "64.50", "Call minutes a month": "0", "Newsletter emails a month": "1,500" }, "Save plan");
  await waitFor(() => expect(fetch.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(true));
  const body = fetch.mock.calls.find(([, init]) => init?.method === "PUT")?.[1]?.body;
  expect(JSON.parse(String(body))).toEqual({ price_cents: 6450, call_minutes: 0, extra_minute_cents: null, chats: 200, daily_ai_limit_micros: 2_000_000, newsletter_emails: 1500,
    more_businesses: false, automations: true, supplies: false, quickbooks: false, zapier: false, outbound_calls: false, colleagues: false, reason: "New prices" });
});

test("the log says what was changed in a plan", async () => {
  const from = { price_cents: 5999, call_minutes: 0, extra_minute_cents: null, daily_ai_limit_micros: 2_000_000, zapier: true, automations: false, chats: 200 };
  const to = { ...from, price_cents: 6450, call_minutes: 1000, extra_minute_cents: 35, daily_ai_limit_micros: 3_000_000, zapier: false, automations: true };
  serve({ ...unlocked, "GET /platform-admin/log": () => Response.json([
    { id: "l1", created_at: "2027-01-02T00:00:00Z", action: "change_plan", business_id: null, reason: "New prices", changes: { plan: "professional", from, to } },
    { id: "l2", created_at: "2027-01-01T00:00:00Z", action: "change_plan", business_id: null, reason: "Nothing", changes: { plan: "professional", from, to: from } }]) });
  open("/admin");
  fireEvent.click(await screen.findByRole("button", { name: "Access log" }));
  expect(await screen.findByText("Changed the Professional plan: price from $59.99 to $64.50, call minutes from 0 to 1,000, extra minute from none to $0.35, Claude’s daily limit from $2.00 to $3.00, Automations added, Zapier taken away")).toBeTruthy();
  expect(screen.getByText("Changed the Professional plan")).toBeTruthy();
});

test("a locked admin page asks for the code again", async () => {
  serve({ ...unlocked, "GET /platform-admin/businesses": problem(403, "admin_locked", "Enter your password and code to open the admin page.") });
  open("/admin");
  fireEvent.click(await screen.findByRole("button", { name: "Enter your password and code" }));
  expect(await screen.findByLabelText("6-digit code")).toBeTruthy();
});

test("moving between Messages and Call History never breaks either page", async () => {
  serve({ "GET /calls": () => Response.json([]), "GET /approvals?status=pending": () => Response.json([]) });
  open("/messages");
  expect(await screen.findByText("No messages in your latest 50 calls.")).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Call History" }));
  expect(await screen.findByText(/^No calls yet/)).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Messages" }));
  expect(await screen.findByText("No messages in your latest 50 calls.")).toBeTruthy();
});

test("a page that breaks says so and leaves the menu working", async () => {
  vi.spyOn(console, "error").mockImplementation(() => undefined); // React reports the error it caught
  serve({ "GET /calls": () => Response.json({ not: "a list" }), "GET /approvals?status=pending": () => Response.json([]) });
  open("/messages");
  expect((await screen.findByRole("alert")).textContent).toContain("Something went wrong on this page");
  fireEvent.click(screen.getByRole("link", { name: "Dashboard" }));
  expect(await screen.findByText("Closed now")).toBeTruthy();
  expect(screen.queryByText(/Something went wrong/)).toBeNull();
  vi.mocked(console.error).mockRestore();
});

test("an invoice says how far a disputed payment has got, and when to answer", async () => {
  const payment = { mode: "live", amount_cents: 24000, fee_cents: 240, refunded_cents: 0, currency: "USD", disputed: false, unexpected: false, paid_at: "2027-01-02T10:00:00Z", dispute: null, answer_by: null };
  const by = "2027-01-08T18:00:00Z";
  for (const [now, says] of [
    [{ dispute: "asked", answer_by: by }, /No money was taken back. Answer by January 8, 2027/],
    [{ dispute: "asked" }, /asked about this payment. No money was taken back/],
    [{ dispute: "open", disputed: true, answer_by: by }, /Answer by January 8, 2027 .*or the money is lost/],
    [{ dispute: "waiting", disputed: true }, /has your answer/],
    [{ dispute: "lost", disputed: true }, /decided for the customer/],
    [{ dispute: "won" }, /decided in your favor/],
    [{ refunded_cents: 5000 }, /\$50.00 refunded. The site fee isn’t returned/],
  ] as const) {
    serve({
      "GET /documents/d1": () => Response.json({ ...aDraft, kind: "invoice", number: "INV-0001", source: "manual", status: "paid", paid_online: true, issued_on: "2027-01-02", paid_on: "2027-01-02" }),
      "GET /documents/d1/payments": () => Response.json({ pay_url: null, payments: [{ ...payment, ...now }] }),
      "GET /documents/settings": () => Response.json(options),
    });
    open("/quotes/d1");
    expect(await screen.findByText(says)).toBeTruthy();
    cleanup();
  }
});

test("a card payment shows on the open invoice, and in the list, without a reload", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    let paid = false;
    const invoice = () => ({ ...aDraft, kind: "invoice", number: "INV-0001", source: "manual", status: paid ? "paid" : "issued", paid_online: paid, issued_on: "2027-01-02", paid_on: paid ? "2027-01-02" : null });
    const fetch = serve({
      "GET /documents/d1": () => Response.json(invoice()),
      "GET /documents/d1/payments": () => Response.json({ pay_url: null, payments: [] }),
      "GET /documents": () => Response.json([invoice()]),
      "GET /documents/settings": () => Response.json(options),
    });
    const asked = (path: string) => fetch.mock.calls.filter(([url]) => url === `/api/v1${path}`).length;
    open("/quotes/d1");
    expect(await screen.findByText("Issued", { selector: "dd" })).toBeTruthy();
    paid = true;
    await vi.advanceTimersByTimeAsync(6000);
    expect(await screen.findByText("Paid by card")).toBeTruthy();
    const looks = asked("/documents/d1");
    await vi.advanceTimersByTimeAsync(20_000);
    expect(asked("/documents/d1")).toBe(looks); // nothing left to wait for
    paid = false;
    fireEvent.click(screen.getByRole("link", { name: "All quotes and invoices" }));
    expect((await screen.findAllByText(/INV-0001/)).length).toBeGreaterThan(0);
    await waitFor(() => expect(screen.queryByText(/Paid by card/)).toBeNull());
    paid = true;
    await vi.advanceTimersByTimeAsync(6000);
    expect((await screen.findAllByText(/Paid by card/)).length).toBeGreaterThan(0);
  } finally {
    vi.useRealTimers();
  }
});

const mentions = { appointment_finished: ["customer_name", "service"], quote_accepted: ["customer_name", "number"], schedule: ["customer_name"], invoice_unpaid: ["customer_name", "due_date"] };
const thanks = {
  id: "a1", name: "Thank them", enabled: true, trigger: "appointment_finished", wait_hours: 24, schedule: null, next_run_at: null,
  customer_id: null, customer_name: null, created_at: "2027-01-01T00:00:00Z",
  do: { action: "email_customer", subject: "Thanks", body: "Hello", mode: "send" },
};
const automated = (more: object = {}, runs: object[] = []) => ({
  "GET /automations": () => Response.json({ included: true, plans: ["Executive", "Premier"], mentions, suggestions: [], items: [], ...more }),
  "GET /automations/runs": () => Response.json(runs),
  "GET /services": () => Response.json([
    { id: "s1", name: "Standard clean", active: true, price_type: "fixed", price_minor: 15000 },
    { id: "s2", name: "Windows", active: true, price_type: "per_unit", price_minor: 500 },
  ]),
});
const bodyOf = (fetch: ReturnType<typeof serve>, method: string) => {
  const call = fetch.mock.calls.find(([, init]) => init?.method === method);
  return JSON.parse(String(call?.[1]?.body)) as unknown;
};

test("an automation is added from a starter, and its email waits for the owner", async () => {
  const fetch = serve({ ...automated(), "POST /automations": () => Response.json(thanks, { status: 201 }) });
  open("/automations");
  fireEvent.click(await screen.findByRole("button", { name: "Remind about an unpaid invoice" }));
  expect(screen.getByText(/{due_date}/, { selector: "p" })).toBeTruthy();
  await fill({ "Days after the due date": "5", Subject: "Invoice {number}" }, "Add automation");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toMatchObject({
    trigger: "invoice_unpaid", wait_hours: 120, schedule: null, customer_id: null,
    do: { action: "email_customer", subject: "Invoice {number}", mode: "draft" },
  }));
  expect(await screen.findByRole("button", { name: "Start from nothing" })).toBeTruthy(); // the form closed
});

test("an idea for the industry is saved only when the owner adds it", async () => {
  const idea = { name: "Order the parts", trigger: "quote_accepted", wait_hours: 0, schedule: null,
    do: { action: "add_task", title: "Order parts for quote {number}", notes: null, due_in_days: 0, remind: false } };
  const fetch = serve({ ...automated({ suggestions: [idea] }), "POST /automations": () => Response.json(thanks, { status: 201 }) });
  open("/automations");
  fireEvent.click(await screen.findByRole("button", { name: "Order the parts" }));
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "Add automation" }));
  await waitFor(() => expect(bodyOf(fetch, "POST")).toMatchObject({ name: "Order the parts", enabled: true, trigger: "quote_accepted", do: idea.do }));
});

test("a scheduled document needs a customer and a service with one stored price", async () => {
  const fetch = serve({ ...automated(), "POST /automations": () => Response.json(thanks, { status: 201 }),
    "GET /customers*": () => Response.json([{ id: "c1", display_name: "Dana", contacts: [] }]) });
  open("/automations");
  fireEvent.click(await screen.findByRole("button", { name: "A task every week" }));
  await fill({ "How often": "month", "Day of the month": "31", "Do this": "prepare_document" }, "Add automation");
  expect((await screen.findByText("Choose the customer it is for.")).closest("[role=alert]")).toBeTruthy();
  fireEvent.change(screen.getByLabelText("Customer"), { target: { value: "Dana" } });
  fireEvent.click(await screen.findByRole("button", { name: "Dana" }));
  fireEvent.click(screen.getByRole("button", { name: "Add automation" }));
  expect(await screen.findByText("Add at least one service.")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add a service" }));
  expect(screen.queryByRole("option", { name: "Windows" })).toBeNull();
  await fill({ "Quantity 1": "2" }, "Add automation");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toMatchObject({
    trigger: "schedule", wait_hours: 0, customer_id: "c1", schedule: { every: "month", at: "09:00", weekday: null, month_day: 31 },
    do: { action: "prepare_document", kind: "invoice", copy_quote: false, lines: [{ service_id: "s1", quantity: "2" }] },
  }));
});

test("an automation says what it does without asking, and can be turned off", async () => {
  const run = { id: "r1", automation_id: "a1", name: "Thank them", action: "email_customer", due_at: "2027-01-02T00:00:00Z", customer_id: null, customer_name: null };
  const fetch = serve({
    ...automated({ items: [thanks] }, [
      { ...run, status: "stopped", note: "It went round in a circle.", finished_at: "2027-01-02T00:00:00Z", made_id: null },
      { ...run, id: "r2", action: "prepare_document", status: "done", note: null, finished_at: "2027-01-02T00:00:00Z", made_id: "d1" },
    ]),
    "PUT /automations/a1": () => Response.json({ ...thanks, enabled: false }),
  });
  open("/automations");
  expect(await screen.findByText(/then 1 day later. Emails the customer without asking you/)).toBeTruthy();
  expect(await screen.findByText("It went round in a circle.")).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open the draft" }).getAttribute("href")).toBe("/quotes/d1");
  fireEvent.click(screen.getByRole("button", { name: "Turn off Thank them" }));
  await waitFor(() => expect(bodyOf(fetch, "PUT")).toEqual({
    name: "Thank them", enabled: false, trigger: "appointment_finished", wait_hours: 24, schedule: null, customer_id: null, do: thanks.do,
  }));
});

test("a smaller plan is told which plans have automations, and an admin only looks", async () => {
  serve(automated({ included: false, items: [thanks] }));
  open("/automations");
  expect(await screen.findByText(/come with the Executive and Premier plans/)).toBeTruthy();
  expect(screen.getByRole("link", { name: "See plans" })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Start from nothing" })).toBeNull();
  cleanup();
  serve({ ...automated({ items: [thanks] }), "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) });
  open("/automations");
  expect(await screen.findByText("Only the owner can change automations.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Turn off/ })).toBeNull();
});

const paper = { id: "p1", name: "Harbor Paper", order_by: "email", email: "orders@example.com", phone: null, website: null, account_number: null, notes: null };
const windows = { ...paper, id: "p2", name: "Clear Windows", order_by: "phone", email: null, phone: "+13125550177" };
const towels = { id: "i1", supplier_id: "p1", name: "Towels", quantity: "2.00", unit: "cases", link: null, every: "week", every_count: 2, next_on: "2027-01-18" };
const waitingOrder = {
  id: "o1", supplier_id: "p1", supplier_name: "Harbor Paper", source: "schedule", status: "draft", order_by: "email", contact: "orders@example.com", account_number: null,
  lines: [{ supply_id: "i1", name: "Towels", quantity: "2.00", unit: "cases", link: null }], note: null, email_subject: "Order from Us", email_text: "Hello Harbor Paper,",
  seen: "abc", created_at: "2027-01-04T06:00:00Z", ordered_at: null,
};
const stocked = (orders: object[] = [], more: object = {}) => ({
  "GET /supplies": () => Response.json({ included: true, plans: ["Executive", "Premier"], can_email: true, suppliers: [paper, windows], supplies: [towels], ...more }),
  "GET /supplies/orders": () => Response.json(orders),
});
const asAdmin = { "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) };

test("an owner reads an order and approves exactly that one", async () => {
  const fetch = serve({ ...stocked([waitingOrder]), "POST /supplies/orders/o1/approve": () => Response.json({ ...waitingOrder, status: "queued" }) });
  open("/supplies");
  expect(await screen.findByText("Hello Harbor Paper,")).toBeTruthy();
  expect(screen.getByText(/Prepared on schedule/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Approve and send" }));
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({ seen: "abc" }));
});

test("an order by phone shows the number, and the owner says it is placed", async () => {
  serve(stocked([{ ...waitingOrder, supplier_name: "Clear Windows", order_by: "phone", contact: "+13125550177", email_subject: null, email_text: null }]));
  open("/supplies");
  expect(await screen.findByRole("button", { name: "I’ve placed this order" })).toBeTruthy();
  expect(screen.getAllByRole("link", { name: "(312) 555-0177" })[0]?.getAttribute("href")).toBe("tel:+13125550177");
  expect(screen.queryByText("Read the email")).toBeNull();
});

test("an admin prepares orders but can't approve one, and a smaller plan only looks", async () => {
  serve({ ...stocked([waitingOrder]), ...asAdmin });
  open("/supplies");
  expect(await screen.findByText(/Only the owner can approve one/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Approve and send" })).toBeNull();
  expect(screen.getByRole("button", { name: "Prepare an order to Harbor Paper" })).toBeTruthy();
  cleanup();
  serve(stocked([waitingOrder], { included: false }));
  open("/supplies");
  expect(await screen.findByText(/come with the Executive and Premier plans/)).toBeTruthy();
  for (const gone of [/Approve/, /Prepare an order/, "Add a supplier", /Change the order/]) expect(screen.queryByRole("button", { name: gone })).toBeNull();
  expect(screen.getByRole("button", { name: "Discard the order to Harbor Paper" })).toBeTruthy();
});

test("an emailed order needs the business's own address first", async () => {
  serve(stocked([waitingOrder], { can_email: false }));
  open("/supplies");
  expect((await screen.findByRole("button", { name: "Approve and send" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText(/so the supplier can answer you/)).toBeTruthy();
});

test("a supplier and a supply on a schedule are added", async () => {
  const fetch = serve({ ...stocked(), "POST /supplies/suppliers": () => Response.json(windows, { status: 201 }), "POST /supplies/items": () => Response.json(towels, { status: 201 }) });
  open("/supplies");
  expect(await screen.findByText(/2 cases, every 2 weeks. Next: January 18, 2027/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Add a supplier" }));
  await fill({ Supplier: "Clear Windows", "How you order": "phone", "Their phone": "3125550177" }, "Add supplier");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({
    name: "Clear Windows", order_by: "phone", email: null, phone: "3125550177", website: null, account_number: null, notes: null,
  }));
  fetch.mockClear();
  fireEvent.click(await screen.findByRole("button", { name: "Add something you buy from Clear Windows" }));
  await fill({ "What you buy": "Window cleaning", "Needed again": "month" }, "Add it");
  await fill({ "How many months between orders": "3", "Prepare the next order on": "2099-01-31" }, "Add it");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({
    supplier_id: "p2", name: "Window cleaning", quantity: "1", unit: null, link: null, every: "month", every_count: 3, next_on: "2099-01-31",
  }));
});

test("an order starts from the list or from a past one, and can be changed", async () => {
  const past = { ...waitingOrder, id: "o2", status: "failed", seen: null, lines: [{ ...waitingOrder.lines[0], quantity: "5.00" }] };
  const fetch = serve({ ...stocked([past]), "POST /supplies/orders": () => Response.json(waitingOrder, { status: 201 }) });
  open("/supplies");
  expect(await screen.findByText("Couldn’t be sent")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Prepare an order to Harbor Paper" }));
  expect((screen.getByLabelText("Quantity 1") as HTMLInputElement).value).toBe("2");
  // The arrows move by whole ones: "any" still takes a typed 2.25, and 0.01 made 1 into 1.01.
  expect((screen.getByLabelText("Quantity 1") as HTMLInputElement).step).toBe("any");
  fireEvent.click(screen.getByRole("button", { name: "Order again from Harbor Paper" }));
  expect((screen.getByLabelText("Quantity 1") as HTMLInputElement).value).toBe("5");
  fireEvent.click(screen.getByRole("button", { name: "Add an item" }));
  await fill({ "Item 2": "Soap", "Note (optional)": "Back door" }, "Save the order");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({
    supplier_id: "p1", note: "Back door",
    lines: [{ supply_id: "i1", name: "Towels", quantity: "5", unit: "cases", link: null }, { supply_id: null, name: "Soap", quantity: "1", unit: null, link: null }],
  }));
});

const news = {
  id: "n1", kind: "newsletter", status: "draft", subject: "Spring news", heading: "Spring is here", body: "Hello.", button_label: null, button_url: null,
  picture_text: null, created_at: "2027-01-01T00:00:00Z", approved_at: null, finished_at: null, people: 0, sent: 0, skipped: 0, failed: 0,
};
const onList = [
  { customer_id: "c1", name: "Dana", email: "dana@example.org", state: "agreed", how: "In person", agreed_at: "2027-01-01T00:00:00Z", ended_at: null },
  { customer_id: "c2", name: "Lee", email: "lee@example.org", state: "not_asked", how: null, agreed_at: null, ended_at: null },
  { customer_id: "c3", name: "Sam", email: "sam@example.org", state: "unsubscribed", how: "In person", agreed_at: "2027-01-01T00:00:00Z", ended_at: "2027-01-05T00:00:00Z" },
];
const newsletters = (more: object = {}, one: object = {}) => ({
  "GET /newsletters": () => Response.json({ included: true, plans: ["Professional", "Executive", "Premier"], monthly: 1000, used: 200, renews_at: "2027-02-01T12:00:00Z", audience: 2, has_address: true, items: [news], ...more }),
  "GET /newsletters/people*": () => Response.json(onList),
  "GET /newsletters/n1": () => Response.json({ ...news, ...one }),
  "GET /newsletters/n1/preview": () => Response.json({ html: "<p>Hello.</p>" }),
});

test("consent is recorded for the people chosen, and an unsubscriber can't be chosen", async () => {
  const fetch = serve({ ...newsletters(), "POST /newsletters/people/agreed": () => new Response(null, { status: 204 }) });
  open("/newsletters");
  expect(await screen.findByText(/200 of 1,000 emails used/)).toBeTruthy();
  expect(await screen.findByRole("heading", { name: "On the list (2)" })).toBeTruthy();
  expect(screen.queryByRole("checkbox", { name: "Choose sam@example.org" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Search"), { target: { value: "le e" } });
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => String(url).endsWith("/newsletters/people?q=le%20e"))).toBe(true));
  expect(screen.getByText(/Only they can undo this/)).toBeTruthy();
  fireEvent.click(screen.getByRole("checkbox", { name: "Choose lee@example.org" }));
  expect((screen.getByRole("checkbox", { name: /agreed to get newsletters/ }) as HTMLInputElement).required).toBe(true);
  fireEvent.click(screen.getByRole("checkbox", { name: /agreed to get newsletters/ }));
  await fill({ "How they agreed": "By phone" }, "Add to the list");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({ emails: ["lee@example.org"], how: "By phone", confirmed: true }));
});

test("the assistant's draft fills in the form, and nothing is kept until it is saved", async () => {
  const draft = { subject: "Windows", heading: "Clear views", body: "We do windows.", to_check: ["The date"] };
  const fetch = serve({ ...newsletters(), "POST /newsletters/suggest": () => Response.json(draft), "POST /newsletters": () => Response.json(news, { status: 201 }) });
  open("/newsletters");
  fireEvent.click(await screen.findByRole("button", { name: "Make a flyer" }));
  await fill({ "Let your assistant draft it (optional)": "Windows" }, "Draft it for me");
  expect(await screen.findByText("The date")).toBeTruthy();
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe("We do windows.");
  const posts = () => fetch.mock.calls.filter(([, init]) => init?.method === "POST").map(([, init]) => JSON.parse(String(init?.body)) as unknown);
  expect(posts()).toEqual([{ kind: "flyer", about: "Windows" }]);
  fireEvent.click(screen.getByRole("button", { name: "Save draft" }));
  await waitFor(() => expect(posts()[1]).toEqual({ kind: "flyer", subject: "Windows", heading: "Clear views", body: "We do windows.", button_label: null, button_url: null }));
});

test("sending asks once more with the number of people, and not with unsaved changes", async () => {
  const fetch = serve({ ...newsletters(), "POST /newsletters/n1/send": () => Response.json({ ...news, status: "sending", people: 2 }) });
  open("/newsletters/n1");
  const preview = await screen.findByTitle("Preview of the email");
  expect(preview.getAttribute("sandbox")).toBe("");
  fireEvent.click(await screen.findByRole("button", { name: "Send to 2 people" }));
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  fireEvent.change(screen.getByLabelText("Heading"), { target: { value: "Changed" } });
  expect(screen.queryByRole("button", { name: "Yes, send to 2 people" })).toBeNull();
  expect(screen.getByText("Save your changes first.")).toBeTruthy();
  cleanup();
  const again = serve({ ...newsletters(), "POST /newsletters/n1/send": () => Response.json({ ...news, status: "sending", people: 2 }) });
  open("/newsletters/n1");
  fireEvent.click(await screen.findByRole("button", { name: "Send to 2 people" }));
  fireEvent.click(screen.getByRole("button", { name: "Yes, send to 2 people" }));
  await waitFor(() => expect(bodyOf(again, "POST")).toEqual({ people: 2 }));
});

test("what stands in the way of sending is said", async () => {
  serve(newsletters({ has_address: false }));
  open("/newsletters/n1");
  expect(await screen.findByText(/The law asks for a postal address/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Send to/ })).toBeNull();
  cleanup();
  serve(newsletters({ used: 999 }));
  open("/newsletters/n1");
  expect(await screen.findByText(/Your plan has 1 emails? left/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Send to/ })).toBeNull();
  cleanup();
  serve({ ...newsletters(), "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) });
  open("/newsletters/n1");
  expect(await screen.findByText("Only the owner can send it.")).toBeTruthy();
  cleanup();
  serve(newsletters({ included: false }));
  open("/newsletters");
  expect(await screen.findByText(/come with the Professional, Executive and Premier plans/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Write a newsletter" })).toBeNull();
});

test("what was sent can't be changed, and says who was left out", async () => {
  serve(newsletters({}, { status: "sent", people: 5, sent: 3, skipped: 1, failed: 1, finished_at: "2027-01-02T00:00:00Z" }));
  open("/newsletters/n1");
  expect(await screen.findByText(/Sent to 3 people/)).toBeTruthy();
  expect(screen.getByText(/1 left out/)).toBeTruthy();
  expect(screen.getByText(/1 not sent/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Save changes" })).toBeNull();
  expect(screen.getByRole("button", { name: "Copy to a new draft" })).toBeTruthy();
});

test("a pause says why, and nothing can be sent until it is lifted", async () => {
  const paused = { reason: "bounces", emails: 100, harmed: 6, created_at: "2027-01-02T00:00:00Z" };
  serve(newsletters({ paused }));
  open("/newsletters/n1");
  expect(await screen.findByText(/6 of the last 100 emails came back because the address doesn’t work/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Send to/ })).toBeNull();
  cleanup();
  serve(newsletters({ paused: { ...paused, reason: "complaints" } }, { status: "sent", people: 151, sent: 100, stopped: 51, undelivered: 6, complained: 1, finished_at: "2027-01-02T00:00:00Z" }));
  open("/newsletters/n1");
  expect(await screen.findByText(/Stopped after 100 of 151/)).toBeTruthy();
  expect(screen.getByText(/^51 not sent/)).toBeTruthy();
  expect(screen.getByText(/^6 came back/)).toBeTruthy();
  expect(screen.getByText(/^1 marked as spam\. That person is off your list/)).toBeTruthy();
});

test("an address that doesn't work can't be chosen again", async () => {
  const gone = { customer_id: "c4", name: "Kim", email: "kim@example.org", state: "undeliverable", how: "In person", agreed_at: "2027-01-01T12:00:00Z", ended_at: "2027-01-05T12:00:00Z" };
  serve({ ...newsletters(), "GET /newsletters/people*": () => Response.json([...onList, gone]) });
  open("/newsletters");
  expect(await screen.findByText(/^Off the list since Jan 5, 2027: emails to this address come back/)).toBeTruthy();
  expect(screen.queryByRole("checkbox", { name: "Choose kim@example.org" })).toBeNull();
  expect(screen.getByRole("checkbox", { name: "Choose lee@example.org" })).toBeTruthy();
});

test("unsubscribing takes one press, and opening the page changes nothing", async () => {
  const token = "t".repeat(43);
  const fetch = serve({
    "POST /unsubscribe/view": () => Response.json({ business: "Example Co", subscribed: true }),
    "POST /unsubscribe": () => Response.json({ business: "Example Co", subscribed: false }),
  });
  open(`/unsubscribe#${token}`);
  const press = await screen.findByRole("button", { name: "Unsubscribe" });
  const urls = () => fetch.mock.calls.map(([url]) => String(url)).filter((u) => u.endsWith("/unsubscribe"));
  expect(urls()).toEqual([]);
  fireEvent.click(press);
  expect(await screen.findByRole("heading", { name: "You’re unsubscribed" })).toBeTruthy();
  expect(urls()).toHaveLength(1);
  expect(screen.getByRole("button", { name: "Get them again" })).toBeTruthy();
  cleanup();
  open("/unsubscribe");
  expect(await screen.findByRole("heading", { name: "This was a test copy" })).toBeTruthy();
});

const books = {
  included: true, plans: ["Executive", "Premier"], mode: "live", connected: true, company_name: "Bright Harbor Cleaning", connected_at: "2027-01-04T15:00:00Z",
  last_sent_at: null, problem: null, waiting: 0, failed: [], failures: 0,
};
const noBooks = { ...books, connected: false, company_name: null, connected_at: null };
const noZaps = {
  included: true, plans: ["Executive", "Premier"], app_url: "https://zapier.com/invite", connected: false, key_ending: null, created_at: null, last_used_at: null, events: [],
};
const zaps = { ...noZaps, connected: true, key_ending: "wxyz", created_at: "2027-01-04T15:00:00Z", last_used_at: "2027-01-05T15:00:00Z", events: ["lead_added", "invoice_paid", "lead_added"] };
const linked = (quickbooks: object, zapier: object = noZaps, more: object = {}) => ({
  "GET /integrations": () => Response.json({ quickbooks, zapier, calendars: 1, calendar_problems: 0, phone_numbers: 0, ...more }),
});
const part = async (name: string) => within(await screen.findByRole("region", { name }));

test("an owner connects QuickBooks at Intuit and is told how it went", async () => {
  const assign = vi.fn();
  vi.stubGlobal("location", { ...window.location, assign });
  serve({ ...linked(noBooks), "POST /integrations/quickbooks/sign-in": () => Response.json({ url: "https://appcenter.intuit.com/x" }) });
  open("/integrations?quickbooks_error=sign_in_cancelled");
  const card = await part("QuickBooks Online");
  expect(card.getByText("Not connected")).toBeTruthy();
  expect(screen.getByText(/nothing was connected/)).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Connect QuickBooks" }));
  await waitFor(() => expect(assign).toHaveBeenCalledWith("https://appcenter.intuit.com/x"));
  cleanup();
  serve(linked(books));
  open("/integrations?connected=quickbooks");
  expect((await part("QuickBooks Online")).getByText("Connected")).toBeTruthy();
  expect(screen.getByText(/QuickBooks is connected/)).toBeTruthy();
  expect(screen.queryByText(/practice|Test mode/)).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
  expect(screen.queryByText(/QuickBooks is connected/)).toBeNull();
});

test("invoices QuickBooks didn’t take say why and can be tried again", async () => {
  const failed = [
    { document_id: "d1", number: "INV-0007", problem: "sales_tax_off", code: null },
    { document_id: "d2", number: "INV-0006", problem: "refused", code: "2020" },
  ];
  const fetch = serve({ ...linked({ ...books, failures: 2, waiting: 1, failed }), "POST /integrations/quickbooks/send": () => Response.json({}, { status: 202 }) });
  open("/integrations");
  const card = await part("QuickBooks Online");
  expect(card.getByText("2 invoices need a look")).toBeTruthy();
  expect(card.getByText("1 invoice is waiting to be sent.")).toBeTruthy();
  expect(card.getByText(/sales tax is turned off in QuickBooks/)).toBeTruthy();
  expect(card.getByText(/Its number for this is 2020/)).toBeTruthy();
  expect(card.getByRole("link", { name: "INV-0007" }).getAttribute("href")).toBe("/quotes/d1");
  fireEvent.click(card.getByRole("button", { name: "Try them again" }));
  await waitFor(() => expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(true));
});

test("a QuickBooks sign-in that ended is offered again, and can be disconnected", async () => {
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const fetch = serve({ ...linked({ ...books, problem: "signed_out", waiting: 2 }), "DELETE /integrations/quickbooks": () => new Response(null, { status: 204 }) });
  open("/integrations");
  const card = await part("QuickBooks Online");
  expect(card.getByText("Needs attention")).toBeTruthy();
  expect(card.getByText(/no longer accepts the sign-in/)).toBeTruthy();
  expect(card.getByRole("button", { name: "Connect again" })).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "Disconnect QuickBooks" }));
  await waitFor(() => expect(fetch.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(true));
});

test("practice and test connections are labelled, and a site without them says so", async () => {
  serve(linked({ ...books, mode: "mock" }));
  open("/integrations");
  expect(await screen.findByText(/not a real one: nothing leaves this site/)).toBeTruthy();
  cleanup();
  serve(linked({ ...noBooks, mode: "sandbox" }));
  open("/integrations");
  expect(await screen.findByText(/test companies only, not real books/)).toBeTruthy();
  cleanup();
  serve(linked({ ...noBooks, mode: "off" }, { ...noZaps, app_url: null }));
  open("/integrations");
  expect(await screen.findByText("QuickBooks isn’t set up on this site yet.")).toBeTruthy();
  expect(screen.getByText("Zapier isn’t set up on this site yet.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Connect/ })).toBeNull();
});

test("a Zapier key is shown once, and replacing it asks first", async () => {
  let connected = false;
  serve({
    "GET /integrations": () => Response.json({ quickbooks: noBooks, zapier: connected ? { ...zaps, last_used_at: null, events: [] } : noZaps, calendars: 0, calendar_problems: 0, phone_numbers: 0 }),
    "POST /integrations/zapier/key": () => { connected = true; return Response.json({ key: "zk_secret_wxyz" }, { status: 201 }); },
  });
  open("/integrations");
  const card = await part("Zapier");
  fireEvent.click(card.getByRole("button", { name: "Connect Zapier" }));
  expect(await card.findByText("zk_secret_wxyz")).toBeTruthy();
  expect(card.getByRole("link", { name: "Add our app in Zapier" }).getAttribute("href")).toBe("https://zapier.com/invite");
  expect(await card.findByText("Waiting for Zapier")).toBeTruthy();
  fireEvent.click(card.getByRole("button", { name: "I’ve saved it" }));
  expect(screen.queryByText("zk_secret_wxyz")).toBeNull();
  const confirm = vi.spyOn(window, "confirm").mockReturnValue(false);
  fireEvent.click(card.getByRole("button", { name: "Make a new key" }));
  expect(confirm).toHaveBeenCalled();
  expect(screen.queryByText("zk_secret_wxyz")).toBeNull();
});

test("what Zaps hear of is listed, and a smaller plan or an admin can't connect", async () => {
  serve(linked(books, zaps, { calendar_problems: 1, phone_numbers: 1 }));
  open("/integrations");
  expect(await screen.findByText(/3 Zaps are told of a new lead and a paid invoice\./)).toBeTruthy();
  expect(screen.getByRole("link", { name: "Your own calendar" }).closest("li")?.textContent).toContain("Needs attention");
  cleanup();
  serve(linked({ ...noBooks, included: false }, { ...zaps, included: false }));
  open("/integrations");
  expect(await screen.findByText(/QuickBooks comes with the Executive and Premier plans/)).toBeTruthy();
  expect(screen.getByText(/Your Zaps are stopped/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Connect|new key/ })).toBeNull();
  expect(screen.getByRole("button", { name: "Disconnect Zapier" })).toBeTruthy();
  cleanup();
  serve({ ...linked(books, zaps), ...asAdmin });
  open("/integrations");
  expect(await screen.findByText("Only the owner can connect or disconnect these.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /onnect|new key/ })).toBeNull();
});

// Calls to customers

const callRules = { starts_at: "09:00:00", ends_at: "18:00:00", weekends: false, daily_most: 10 };
const waitingCall = {
  id: "oc1", customer_id: "p1", customer_name: "Dana Reyes", number: "+13125550177", purpose: "invoice", objective: null, about: "Invoice INV-0004, $460.06, due January 4, 2027",
  status: "waiting", reason: null, unheard: false, opening: "Hello, this is Ava, an AI assistant.", problem: null, seen: "abc", timezone: "America/Los_Angeles",
  due_at: null, created_at: "2027-01-04T15:00:00Z", dialled_at: null, call_id: null,
};
const callPerson = { customer_id: "p1", name: "Dana Reyes", number: "+13125550177", state: "agreed", how: "Signed form", timezone: "America/Los_Angeles", agreed_at: "2027-01-02T15:00:00Z", ended_at: null };
const calling = (calls: object[] = [], more: object = {}, people: object[] = [callPerson]) => ({
  "GET /outbound-calls": () => Response.json({ available: true, practice: false, included: true, plans: ["Premier"], line: "+13125550100", rules: callRules, timezones: ["America/Chicago", "America/Los_Angeles"], calls, ...more }),
  "GET /outbound-calls/people": () => Response.json(people),
  "GET /outbound-calls/subjects?customer_id=p1": () => Response.json([{ kind: "invoice", id: "d1", text: "Invoice INV-0004" }, { kind: "appointment", id: "ap1", text: "Deep clean, Monday" }]),
});

test("an owner sees how a call opens and approves exactly that one", async () => {
  const fetch = serve({ ...calling([waitingCall]), "POST /outbound-calls/oc1/approve": () => Response.json({ ...waitingCall, status: "approved" }) });
  open("/outbound");
  expect(await screen.findByText("Hello, this is Ava, an AI assistant.")).toBeTruthy();
  expect(screen.getByText(/Invoice INV-0004/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Approve the call to Dana Reyes" }));
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({ seen: "abc" }));
});

test("an admin can't approve a call, and a call with a problem can't be approved", async () => {
  serve({ ...calling([waitingCall]), ...asAdmin });
  open("/outbound");
  expect(await screen.findByText(/Only the owner can approve one/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Approve/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "Save hours" })).toBeNull();
  cleanup();
  serve(calling([{ ...waitingCall, problem: "They asked for no more calls." }]));
  open("/outbound");
  expect((await screen.findByRole("button", { name: /Approve the call/ }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("They asked for no more calls.")).toBeTruthy();
});

test("nothing can be prepared while calls are off, not in the plan, or without a number", async () => {
  for (const [more, said] of [
    [{ available: false }, /aren’t switched on for this site yet/],
    [{ included: false }, /come with the Premier plan/],
    [{ line: null }, /needs a phone number of its own/],
  ] as const) {
    serve(calling([], more));
    open("/outbound");
    expect(await screen.findByText(said)).toBeTruthy();
    expect(await screen.findByRole("button", { name: "Take Dana Reyes off the list" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Prepare a call/ })).toBeNull();
    cleanup();
  }
  serve(calling([], { practice: true }));
  open("/outbound");
  expect(await screen.findByText(/\[MOCK\]/)).toBeTruthy();
});

test("a call is prepared with a reason and a promise that it isn't selling", async () => {
  const fetch = serve({ ...calling(), "POST /outbound-calls": () => Response.json(waitingCall, { status: 201 }) });
  open("/outbound");
  fireEvent.click(await screen.findByRole("button", { name: "Prepare a call to Dana Reyes" }));
  await fill({ "Why call them": "information", "What should it ask or tell them?": "Ask for the gate code form." }, "Prepare for approval");
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false); // not before the promise
  fireEvent.click(screen.getByLabelText("This call doesn’t sell or advertise anything"));
  fireEvent.click(screen.getByRole("button", { name: "Prepare for approval" }));
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({
    customer_id: "p1", number: "+13125550177", purpose: "information", objective: "Ask for the gate code form.", appointment_id: null, document_id: null, not_selling: true,
  }));
});

test("an invoice call names the invoice", async () => {
  const fetch = serve({ ...calling(), "POST /outbound-calls": () => Response.json(waitingCall, { status: 201 }) });
  open("/outbound");
  fireEvent.click(await screen.findByRole("button", { name: "Prepare a call to Dana Reyes" }));
  fireEvent.click(await screen.findByLabelText("This call doesn’t sell or advertise anything"));
  await fill({ "Why call them": "invoice" }, "Prepare for approval");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toMatchObject({ purpose: "invoice", document_id: "d1", objective: null }));
});

test("agreement is recorded with how and where, and only an owner can re-add someone who asked to stop", async () => {
  const stopped = { ...callPerson, state: "stopped", ended_at: "2027-01-03T15:00:00Z" };
  const fetch = serve({ ...calling([], {}, [stopped]), "POST /outbound-calls/people/agreed": () => new Response(null, { status: 204 }) });
  open("/outbound");
  expect(await screen.findByText(/Asked for no more calls/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Record that Dana Reyes agreed" }));
  fireEvent.click(screen.getByLabelText(/agreed to calls from an AI/));
  fireEvent.click(screen.getByLabelText(/agreed again since/));
  await fill({ "How they agreed": "By phone today", "Where they are": "America/Chicago" }, "Save");
  await waitFor(() => expect(bodyOf(fetch, "POST")).toEqual({ number: "+13125550177", how: "By phone today", timezone: "America/Chicago", confirmed: true, again: true }));
  cleanup();
  serve({ ...calling([], {}, [stopped]), ...asAdmin });
  open("/outbound");
  expect(await screen.findByText(/Asked for no more calls/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Record that/ })).toBeNull();
});

test("calls show their time where the customer is, and how they ended", async () => {
  serve(calling([
    { ...waitingCall, id: "oc2", status: "approved", due_at: "2099-01-05T17:00:00Z" },
    { ...waitingCall, id: "oc3", status: "missed", reason: "Nobody answered.", dialled_at: "2027-01-02T17:00:00Z" },
    { ...waitingCall, id: "oc4", status: "dialling", unheard: true, dialled_at: "2027-01-01T17:00:00Z" },
    { ...waitingCall, id: "oc5", status: "done", call_id: "k9", dialled_at: "2027-01-01T17:00:00Z" },
  ]));
  open("/outbound");
  expect(await screen.findByText(/9:00 AM, their time \(Los Angeles\)/)).toBeTruthy();
  expect(screen.getByText("Nobody answered.")).toBeTruthy();
  expect(screen.getByText(/never heard how it went/)).toBeTruthy();
  expect(screen.getByRole("link", { name: /Read what was said/ }).getAttribute("href")).toBe("/calls/k9");
});

test("the call history says which calls the assistant made", async () => {
  serve({ "GET /calls": () => Response.json([{ ...aCall, direction: "outbound" }]) });
  open("/calls");
  expect(await screen.findByText("Your assistant called")).toBeTruthy();
});

// Accounts: two-step sign-in, changes, and colleagues

const twoStep = { on: false, recovery_codes_left: 0, available: true };
const settings = (changes: Record<string, Answer> = {}) => ({
  "GET /auth/sessions": () => Response.json([]), "GET /auth/two-step": () => Response.json(twoStep), ...changes,
});
const member = { ...account, businesses: [{ ...account.businesses[0], role: "member" }] };
const people = [
  { user_id: "1", full_name: "Test Owner", email: "owner@example.com", role: "owner", since: "2027-01-01T00:00:00Z", you: true },
  { user_id: "2", full_name: "Sam Field", email: "sam@example.com", role: "member", since: "2027-01-02T00:00:00Z", you: false },
];
const team = { people, invitations: [], can_invite: true, plans: ["Professional", "Executive", "Premier"] };

test("signing in with two steps asks for the code after the password", async () => {
  let signedIn = false;
  let answer: Answer = problem(403, "code_needed", "Enter the code from your authenticator app.");
  const fetch = serve(settings({
    "GET /auth/me": () => signedIn ? Response.json(account) : problem(401, "not_signed_in", "")(),
    "POST /auth/login": () => answer(),
  }));
  open("/login");
  await fill({ Email: "owner@example.com", Password: "correct horse battery" }, "Sign in");
  expect(await screen.findByRole("heading", { name: "Enter your code" })).toBeTruthy();
  expect(screen.getByRole("alert").textContent).toBe(""); // being asked isn't a mistake
  answer = problem(403, "wrong_code", "That code is wrong, or was already used.");
  await fill({ Code: "111111" }, "Sign in");
  expect(await screen.findByText(/That code is wrong/)).toBeTruthy();
  answer = () => { signedIn = true; return done(); };
  await fill({ Code: "123456" }, "Sign in");
  expect(await screen.findByText("Closed now")).toBeTruthy();
  const last = fetch.mock.calls.filter(([url]) => url.endsWith("/auth/login")).at(-1);
  expect(JSON.parse(String(last?.[1]?.body))).toEqual({ email: "owner@example.com", password: "correct horse battery", code: "123456" });
});

test("turning on two-step sign-in shows the key, then the recovery codes once", async () => {
  let on = false;
  const fetch = serve(settings({
    "GET /auth/two-step": () => Response.json(on ? { on: true, recovery_codes_left: 2, available: true } : twoStep),
    "POST /auth/two-step/start": () => Response.json({ key: "ABCDEFGH", link: "otpauth://totp/x", picture: "M0 0h1v1h-1z", picture_size: 25 }),
    "POST /auth/two-step/confirm": () => { on = true; return Response.json({ codes: ["AAAA-BBBB-CCCC", "DDDD-EEEE-FFFF"] }); },
  }));
  open("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Turn on two-step sign-in" }));
  await fill({ "Current password": "correct horse battery" }, "Continue");
  expect(await screen.findByRole("img", { name: /QR code/ })).toBeTruthy();
  expect(screen.getByText("ABCD EFGH")).toBeTruthy();
  expect(sent(fetch, "POST", "/auth/two-step/start")?.body).toEqual({ password: "correct horse battery" });
  await fill({ "6-digit code from the app": "123 456" }, "Turn on");
  expect(await screen.findByText("DDDD-EEEE-FFFF")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "I’ve saved them" }));
  expect(screen.queryByText("DDDD-EEEE-FFFF")).toBeNull();
  expect(await screen.findByText("2 recovery codes left.")).toBeTruthy();
  // From now on, changes ask for a code as well.
  fireEvent.click(screen.getByRole("button", { name: "Change password" }));
  expect(screen.getByLabelText(/Code from your authenticator app/)).toBeTruthy();
});

test("a site without a key for it says two-step sign-in isn't set up", async () => {
  serve(settings({ "GET /auth/two-step": () => Response.json({ ...twoStep, available: false }) }));
  open("/settings");
  expect(await screen.findByText("It isn’t set up on this site yet.")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Turn on two-step sign-in" })).toBeNull();
});

test("the password and the address are changed from the account page", async () => {
  let password: Answer = problem(422, "weak_password", "This password has appeared in a data breach at another site.");
  const fetch = serve(settings({ "POST /auth/change-password": () => password(), "POST /auth/change-email": done }));
  open("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Change password" }));
  await fill({ "Current password": "correct horse battery", "New password": "another fine phrase" }, "Save new password");
  expect(await screen.findByText(/appeared in a data breach/)).toBeTruthy();
  password = done;
  fireEvent.click(screen.getByRole("button", { name: "Save new password" }));
  expect(await screen.findByText("Password changed. Your other devices were signed out.")).toBeTruthy();
  expect(sent(fetch, "POST", "/auth/change-password")?.body).toEqual({ password: "correct horse battery", new_password: "another fine phrase" });

  fireEvent.click(screen.getByRole("button", { name: "Change email address" }));
  await fill({ "New email address": "new@example.com", "Current password": "correct horse battery" }, "Send the link");
  expect(await screen.findByText(/We sent a link to new@example.com.*nothing changes/)).toBeTruthy();
});

test("a new address is confirmed with the password", async () => {
  const fetch = serve({ ...signedOut, "POST /auth/confirm-new-email": done });
  open("/change-email#a-token");
  await fill({ Password: "correct horse battery" }, "Change my address");
  expect(await screen.findByRole("heading", { name: "Your email address is changed" })).toBeTruthy();
  expect(sent(fetch, "POST", "/auth/confirm-new-email")?.body).toEqual({ token: "a-token", password: "correct horse battery" });
});

test("an owner invites, changes a role and removes someone, each after saying so", async () => {
  const fetch = serve({
    "GET /team": () => Response.json({ ...team, invitations: [{ id: "i1", email: "late@example.com", role: "admin", expires_at: "2027-01-01T00:00:00Z", expired: true }] }),
    "POST /team/invitations": done, "PATCH /team/2": done, "DELETE /team/2": done, "DELETE /team/invitations/i1": done,
  });
  open("/settings/team");
  expect(await screen.findByText("Admin. The link has expired.")).toBeTruthy();
  await fill({ "Their email address": "new@example.com", Role: "admin" }, "Send invitation");
  expect(await screen.findByText("Invitation sent to new@example.com.")).toBeTruthy();
  expect(sent(fetch, "POST", "/team/invitations")?.body).toEqual({ email: "new@example.com", role: "admin" });

  expect(screen.queryByLabelText("Role of Test Owner")).toBeNull(); // the only owner stays one
  fireEvent.change(screen.getByLabelText("Role of Sam Field"), { target: { value: "owner" } });
  expect(screen.getByText(/lets Sam Field do everything you can/)).toBeTruthy();
  expect(sent(fetch, "PATCH", "/team/2")).toBeUndefined();
  fireEvent.click(screen.getByRole("button", { name: "Change role" }));
  await waitFor(() => expect(sent(fetch, "PATCH", "/team/2")?.body).toEqual({ role: "owner" }));

  fireEvent.click(await screen.findByRole("button", { name: "Remove Sam Field" }));
  expect(screen.getByText(/takes away access for Sam Field at once/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Take away access" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url, init]) => url.endsWith("/team/2") && init?.method === "DELETE")).toBe(true));
  fireEvent.click(screen.getByRole("button", { name: "Take back the invitation to late@example.com" }));
  await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith("/team/invitations/i1"))).toBe(true));
});

test("a plan for one person says which plans have colleagues and that they wait", async () => {
  serve({ "GET /team": () => Response.json({ ...team, can_invite: false }) });
  open("/settings/team");
  expect(await screen.findByText(/comes with the Professional, Executive and Premier plans. Until then, only owners can open this business/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Send invitation" })).toBeNull();
  expect(screen.getByRole("button", { name: "Remove Sam Field" })).toBeTruthy(); // still possible
});

test("admins look at the team, members don't, and a member can leave", async () => {
  serve({ "GET /auth/me": () => Response.json({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }), "GET /team": () => Response.json(team) });
  open("/settings/team");
  expect(await screen.findByText("sam@example.com")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Remove|Send/ })).toBeNull();
  cleanup();

  let left = false;
  const fetch = serve(settings({
    "GET /auth/me": () => Response.json(left ? { ...account, businesses: [] } : member),
    "GET /industry-templates": () => Response.json(templates),
    "POST /team/leave": () => { left = true; return done(); },
  }));
  open("/settings/team");
  expect(await screen.findByText(/Only an owner or admin can see who belongs/)).toBeTruthy();
  fireEvent.click(screen.getByRole("link", { name: "Account" }));
  fireEvent.click(await screen.findByRole("button", { name: "Leave Example Co" }));
  fireEvent.click(screen.getByRole("button", { name: "Leave this business" }));
  expect(await screen.findByText(/ask the owner to invite you again/)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Set up a business of my own" }));
  expect(await screen.findByRole("heading", { name: "Set up your business" })).toBeTruthy();
  expect(sent(fetch, "POST", "/team/leave")?.headers).toMatchObject({ "X-Tenant-Id": "b1" });
});

const offer = { business_name: "Example Co", email: "sam@example.com", role: "member", has_account: false };

test("someone new joins a business from the invitation", async () => {
  let joined = false;
  const fetch = serve({
    "GET /auth/me": () => joined ? Response.json(member) : problem(401, "not_signed_in", "")(),
    "GET /site": () => Response.json(site),
    "POST /invitations/look": () => Response.json(offer),
    "POST /invitations/accept-as-new": () => { joined = true; return Response.json({ business_id: "b1" }); },
  });
  open("/invitation#a-token");
  expect(await screen.findByRole("heading", { name: "Join Example Co" })).toBeTruthy();
  await agree();
  await fill({ "Your name": "Sam Field", "Choose a password": "correct horse battery" }, "Create account and join");
  expect(await screen.findByText("Closed now")).toBeTruthy();
  expect(sent(fetch, "POST", "/invitations/accept-as-new")?.body).toEqual({ token: "a-token", full_name: "Sam Field", password: "correct horse battery", terms_version: "2027-01-01" });
});

test("someone with an account signs in first and comes back to the invitation", async () => {
  let signedIn = false;
  serve({
    "GET /auth/me": () => signedIn ? Response.json({ ...account, email: "Sam@example.com" }) : problem(401, "not_signed_in", "")(),
    "POST /invitations/look": () => Response.json({ ...offer, has_account: true }),
    "POST /auth/login": () => { signedIn = true; return done(); },
    "POST /invitations/accept": problem(402, "plan_no_colleagues", "Inviting colleagues comes with Professional."),
  });
  open("/invitation#a-token");
  fireEvent.click(await screen.findByRole("link", { name: "Sign in to join" }));
  await fill({ Email: "sam@example.com", Password: "correct horse battery" }, "Sign in");
  fireEvent.click(await screen.findByRole("button", { name: "Join" }));
  expect(await screen.findByText(/Inviting colleagues comes with Professional/)).toBeTruthy();
});

test("an invitation for another address isn't joined, and a used one says so", async () => {
  serve({ "POST /invitations/look": () => Response.json(offer) });
  open("/invitation#a-token");
  expect(await screen.findByText(/You’re signed in as/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Join|Create/ })).toBeNull();
  cleanup();
  serve({ "POST /invitations/look": problem(400, "invalid_link", "") });
  open("/invitation#a-token");
  expect(await screen.findByText(/Ask for a new invitation/)).toBeTruthy();
});

test("moving down to a plan for one person says colleagues will wait", async () => {
  serve({ "GET /subscription": () => Response.json(onPlan({ ...paying, plan: { ...professional, colleagues: true } })) });
  open("/billing");
  fireEvent.click(await screen.findByRole("button", { name: "Move down to Essential" }));
  expect(screen.getByText(/Colleagues you invited can’t open the business while you’re on it/)).toBeTruthy();
});

test("someone new isn't told they lost a business, even where another person had one open", async () => {
  serve({});
  open("/");
  expect(await screen.findByText("Closed now")).toBeTruthy();
  cleanup();
  serve({ "GET /auth/me": () => Response.json({ ...account, id: "9", businesses: [] }), "GET /industry-templates": () => Response.json(templates) });
  open("/");
  expect(await screen.findByRole("heading", { name: "Set up your business" })).toBeTruthy();
  expect(screen.getByText(/ask its owner to invite you instead/)).toBeTruthy();
});

const oneStep = { "GET /auth/two-step": () => Response.json({ on: false, available: true, recovery_codes_left: 0 }), "GET /auth/sessions": () => Response.json([]) };
const mine = (changes: object, ...others: object[]) => () => Response.json({ ...account, businesses: [{ ...account.businesses[0], erase_after: null, ...changes }, ...others] });
const ahead = (days: number) => new Date(Date.now() + days * 86_400_000).toISOString();

test("an owner deletes a business with the password, and can keep it", async () => {
  let state: object = {};
  const fetch = serve({
    ...oneStep,
    "GET /auth/me": () => mine(state)(),
    "POST /business/delete": () => { state = { status: "deleting", erase_after: ahead(30) }; return Response.json(state); },
    "POST /business/keep": () => { state = {}; return done(); },
  });
  open("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Delete this business" }));
  expect(screen.getByText(/turn that off first/)).toBeTruthy();
  expect(fetch.mock.calls.some(([url]) => url.endsWith("/business/delete"))).toBe(false);
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Delete Example Co" }).disabled).toBe(false));
  await fill({ "Current password": "secret words" }, "Delete Example Co");
  expect(await screen.findByRole("heading", { name: "Example Co is being deleted" })).toBeTruthy();
  expect(screen.queryByRole("navigation")).toBeNull();
  expect(fetch.mock.calls.find(([url]) => url.endsWith("/business/delete"))?.[1]).toMatchObject({ body: JSON.stringify({ password: "secret words" }), headers: { "X-Tenant-Id": "b1" } });
  expect(screen.queryByRole("button", { name: "Delete this business" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Keep this business" }));
  expect(await screen.findByRole("heading", { name: "Settings" })).toBeTruthy();
});

test("the download is saved as a file, and a refusal is shown", async () => {
  const [make, click] = [vi.fn(() => "blob:made"), vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => undefined)];
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: make, revokeObjectURL: vi.fn() }));
  let right = false;
  serve({
    ...oneStep,
    "GET /auth/me": mine({}),
    "POST /business/download": () => right ? new Response("PK", { headers: { "content-type": "application/zip" } }) : problem(403, "wrong_password", "That password is wrong.")(),
  });
  open("/settings");
  fireEvent.click(await screen.findByRole("button", { name: "Download everything" }));
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Download" }).disabled).toBe(false));
  await fill({ "Current password": "wrong" }, "Download");
  expect(await screen.findByText("That password is wrong.")).toBeTruthy();
  expect(make).not.toHaveBeenCalled();
  right = true;
  fireEvent.click(screen.getByRole("button", { name: "Download" }));
  expect(await screen.findByText(/^Downloaded/)).toBeTruthy();
  expect(click).toHaveBeenCalledOnce();
  click.mockRestore();
});

test("a suspended business shows only why, and what its owner may still do", async () => {
  const second = { id: "b2", name: "Second Co", status: "active", role: "owner", is_demo: false, erase_after: null };
  serve({ ...oneStep, "GET /auth/me": mine({ status: "suspended" }, second) });
  open("/customers");
  expect(await screen.findByRole("heading", { name: "Example Co is suspended" })).toBeTruthy();
  for (const name of ["Download everything", "Delete this business", "Delete your account", "Sign out"]) expect(screen.getByRole("button", { name })).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Keep this business" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Business"), { target: { value: "b2" } });
  expect(await screen.findByRole("navigation", { name: "Main" })).toBeTruthy();
});

test("a colleague can’t keep, download or delete a business, and nobody can once the days are over", async () => {
  serve({ ...oneStep, "GET /auth/me": mine({ status: "deleting", role: "admin", erase_after: ahead(3) }) });
  open("/");
  expect(await screen.findByText("An owner can still keep it until then.")).toBeTruthy();
  for (const name of ["Keep this business", "Download everything", "Delete this business"]) expect(screen.queryByRole("button", { name })).toBeNull();
  cleanup();
  serve({ ...oneStep, "GET /auth/me": mine({ status: "deleting", erase_after: ahead(-1) }) });
  open("/");
  expect(await screen.findByText(/The 30 days are over/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Keep this business" })).toBeNull();
});

test("a business closed while its page was open says so", async () => {
  let state: object = {};
  serve({
    ...oneStep,
    "GET /auth/me": () => mine(state)(),
    "GET /dashboard/summary": () => { state = { status: "suspended" }; return problem(403, "business_closed", "This business is closed at the moment.")(); },
  });
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={["/"]}><App /></MemoryRouter>
    </QueryClientProvider>,
  );
  expect(await screen.findByRole("heading", { name: "Example Co is suspended" })).toBeTruthy();
});

test("deleting an account warns about a business only they can keep, and signs them out", async () => {
  let refuse = true;
  serve({
    ...oneStep,
    "GET /auth/me": mine({ status: "deleting", erase_after: ahead(9) }),
    "POST /auth/delete-account": () => refuse ? problem(409, "only_owner", "You are the only owner of Second Co.")() : done(),
  });
  open("/");
  fireEvent.click(await screen.findByRole("button", { name: "Delete your account" }));
  expect(screen.getByText(/Example Co is being deleted. Unless it has another owner/)).toBeTruthy();
  await waitFor(() => expect(screen.getByRole<HTMLButtonElement>("button", { name: "Delete my account" }).disabled).toBe(false));
  await fill({ "Current password": "secret words" }, "Delete my account");
  expect(await screen.findByText("You are the only owner of Second Co.")).toBeTruthy();
  refuse = false;
  fireEvent.click(screen.getByRole("button", { name: "Delete my account" }));
  await waitFor(() => expect(screen.queryByText("Example Co is being deleted")).toBeNull());
});

// The guided setup, and picking a phone number

const stepOrder = ["account", "email_confirmed", "business", "industry", "assistant", "voice", "hours", "services", "knowledge", "permissions", "plan", "number", "test_call", "customer_emails", "calendar", "finish"];
const canWait = ["number", "test_call", "customer_emails", "calendar"];
const setupWith = (changes: Record<string, string> = {}) => {
  const steps = stepOrder.map((step) => ({ step, state: changes[step] ?? "done", can_wait: canWait.includes(step) }));
  const count = (state: string) => steps.filter((s) => s.state === state).length;
  return { steps, done: count("done"), total: steps.length - count("not_included"), finished: (changes.finish ?? "done") === "done" };
};
const now = (value: object): Answer => () => Response.json(value);

test("the dashboard and other pages lead back to an unfinished setup", async () => {
  serve({ "GET /setup": now(setupWith({ voice: "to_do", finish: "to_do" })) });
  open("/");
  expect(await screen.findByRole("heading", { name: "Set up your assistant" })).toBeTruthy();
  expect(screen.getByRole("progressbar", { name: "Setup" }).getAttribute("aria-valuenow")).toBe("14");
  expect(screen.queryByRole("heading", { name: "Get your assistant ready" })).toBeNull();
  cleanup();
  open("/reports");
  expect((await screen.findByRole("link", { name: "Continue setting up" })).getAttribute("href")).toBe("/setup");
  expect(screen.getByText("Setting up: 14 of 16 steps done.")).toBeTruthy();
});

test("a finished setup, a demo and a colleague are not reminded", async () => {
  const own = account.businesses[0];
  for (const [business, setup] of [[own, setupWith()], [{ ...own, is_demo: true }, setupWith({ finish: "to_do" })], [{ ...own, role: "admin" }, setupWith({ finish: "to_do" })]]) {
    const fetch = serve({ "GET /auth/me": now({ ...account, businesses: [business] }), "GET /setup": now(setup as object) });
    open("/");
    expect(await screen.findByRole("heading", { name: "Get your assistant ready" })).toBeTruthy();
    await waitFor(() => expect(fetch.mock.calls.some(([url]) => url.endsWith("/setup"))).toBe((business as { role: string }).role === "owner"));
    expect(screen.queryByRole("link", { name: "Continue setting up" })).toBeNull();
    cleanup();
  }
});

test("setup opens at the first step to do, and looking at a step moves on", async () => {
  let state = setupWith({ permissions: "to_do", plan: "to_do", finish: "to_do" });
  const fetch = serve({
    "GET /setup": () => Response.json(state),
    "GET /assistant/permissions": now([]),
    "GET /subscription": now(onPlan({ plan: null, standing: "plan_needed" })),
    "PUT /setup/permissions": () => { state = setupWith({ plan: "to_do", finish: "to_do" }); return Response.json(state); },
  });
  open("/setup");
  const button = await screen.findByRole("button", { name: /Decide what it may do alone/ });
  await waitFor(() => expect(button.getAttribute("aria-expanded")).toBe("true"));
  expect(screen.queryByRole("button", { name: "Do this later" })).toBeNull(); // it can't wait
  fireEvent.click(await screen.findByRole("button", { name: "This is right" }));
  await waitFor(() => expect(document.activeElement).toBe(screen.getByRole("button", { name: /Choose a plan/ })));
  const sent = fetch.mock.calls.find(([, init]) => init?.method === "PUT");
  expect(sent?.[1]?.body).toBe(JSON.stringify({ choice: "done" }));
  expect((await screen.findByRole("link", { name: "See the plans" })).getAttribute("href")).toBe("/billing");
});

test("setup can't be finished while a needed step is left, and says which", async () => {
  serve({ "GET /setup": now(setupWith({ hours: "to_do", calendar: "later", finish: "to_do" })) });
  open("/setup?step=finish");
  expect(await screen.findByText("These still need doing first:")).toBeTruthy();
  expect(screen.getByText("Set your opening hours")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Finish setting up" })).toBeNull();
});

test("a plan without phone answering has no number to get or call to make", async () => {
  serve({ "GET /setup": now(setupWith({ number: "not_included", test_call: "not_included", finish: "to_do" })) });
  open("/setup?step=number");
  expect(await screen.findByText(/Your plan has no phone answering/)).toBeTruthy();
  expect(screen.getByText("13 of 14 steps done")).toBeTruthy();
});

test("only the owner can set up", async () => {
  serve({ "GET /auth/me": now({ ...account, businesses: [{ ...account.businesses[0], role: "admin" }] }) });
  open("/setup");
  expect(await screen.findByText("Only the owner can set up the business.")).toBeTruthy();
});

const offerOf = (standing: string, more: object = {}) => ({ standing, failed: false, pretend: false, ...more });

test("an owner finds a number, confirms it, and sees it being set up", async () => {
  const fetch = serve({
    "GET /setup": now(setupWith({ number: "to_do", finish: "to_do" })),
    "GET /phone-numbers/offer": now(offerOf("ready", { failed: true })),
    "GET /phone-numbers/available?area_code=312": now([{ e164: "+13125550142", place: "Chicago, IL" }]),
    "POST /phone-numbers": now(offerOf("buying")),
  });
  open("/setup?step=number");
  expect(await screen.findByText("That number couldn’t be set up. Please choose another.")).toBeTruthy();
  expect(screen.queryByText(/Practice numbers/)).toBeNull();
  await fill({ "Area code": "312" }, "Find numbers");
  fireEvent.click(await screen.findByRole("button", { name: /\(312\) 555-0142/ }));
  expect(fetch.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false); // choosing isn't buying
  fireEvent.click(screen.getByRole("button", { name: "Use this number" }));
  expect(await screen.findByText(/Setting up your number/)).toBeTruthy();
  expect(fetch.mock.calls.find(([, init]) => init?.method === "POST")?.[1]?.body).toBe(JSON.stringify({ e164: "+13125550142" }));
});

test("an area code with nothing for sale says so, and pretend numbers are labelled", async () => {
  serve({
    "GET /setup": now(setupWith({ number: "to_do", finish: "to_do" })),
    "GET /phone-numbers/offer": now(offerOf("ready", { pretend: true })),
    "GET /phone-numbers/available?area_code=907": now([]),
  });
  open("/setup?step=number");
  expect(await screen.findByText(/Practice numbers/)).toBeTruthy();
  await fill({ "Area code": "907" }, "Find numbers");
  expect(await screen.findByText(/No numbers are for sale in that area code/)).toBeTruthy();
});

test.each([
  ["plan_needed", /comes with a plan that includes call minutes/], ["no_minutes", /no phone answering/], ["not_paid", /once a payment for your plan/],
  ["full", /No more numbers can be added/], ["off", /The site’s operator connects one/],
])("without a number to pick, the owner is told why: %s", async (standing, text) => {
  serve({ "GET /setup": now(setupWith({ number: "to_do", finish: "to_do" })), "GET /phone-numbers/offer": now(offerOf(standing)) });
  open("/setup?step=number");
  expect(await screen.findByText(text)).toBeTruthy();
  expect(screen.queryByLabelText("Area code")).toBeNull();
});

test("the test call names the number to ring, and says when it has been made", async () => {
  const numbers = { "GET /phone-numbers": now([{ e164: "+13125550142", label: null, connected_at: "2027-01-01T00:00:00Z" }]) };
  serve({ ...numbers, "GET /setup": now(setupWith({ test_call: "to_do", finish: "to_do" })) });
  open("/setup?step=test_call");
  expect((await screen.findByRole("link", { name: "(312) 555-0142" })).getAttribute("href")).toBe("tel:+13125550142");
  cleanup();
  serve({ ...numbers, "GET /setup": now(setupWith({ finish: "to_do" })) });
  open("/setup?step=test_call");
  expect(await screen.findByText(/Your assistant has answered a call/)).toBeTruthy();
});

test("only voices that were recorded can be played", () => {
  const { rerender } = render(<VoiceSamples files={{}} />);
  expect(screen.queryByRole("button")).toBeNull();
  expect(screen.getByText(/You hear the voice when you call/)).toBeTruthy();
  const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
  rerender(<VoiceSamples files={{ "../assets/voices/male.mp3": "/male.mp3" }} />);
  expect(screen.queryByRole("button", { name: "Hear the female voice" })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Hear the male voice" }));
  expect(play).toHaveBeenCalledOnce();
  expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy();
  play.mockRestore();
});
