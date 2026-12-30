/**
 * The acceptance script in docs/PHASE_1.md, in a real browser. The assistant is the labelled mock, so this proves
 * that the parts work together. What Claude itself says is checked by backend/evals.
 */
import { execFileSync } from "node:child_process";
import { createHmac, randomInt, randomUUID } from "node:crypto";
import { expect, test, type Browser, type Page } from "@playwright/test";

// The server believes this header only in tests. Without it, repeated runs would hit the sign-up limit.
const address = () => `10.${randomInt(256)}.${randomInt(256)}.${randomInt(1, 255)}`;
// One for each test: together they would come close to the limit by themselves.
// eslint-disable-next-line no-empty-pattern
test.use({ extraHTTPHeaders: async ({}, give) => { await give({ "X-Test-IP": address() }); } });
const newPage = async (browser: Browser) => (await browser.newContext({ extraHTTPHeaders: { "X-Test-IP": address() } })).newPage();

/** Opens the newest link sent to this address. */
async function openEmailedLink(page: Page, email: string, subject: RegExp) {
  let link: string | undefined;
  await expect(async () => {
    const messages = await (await page.request.get("/api/v1/dev/outbox")).json() as { to: string; subject: string; text: string }[];
    link = messages.find((m) => m.to === email && subject.test(m.subject))?.text.match(/http\S+#\S+/)?.[0];
    expect(link).toBeTruthy();
  }).toPass({ timeout: 15_000 });
  await page.goto(link ?? "");
}

async function signUp(page: Page, email = `${randomUUID()}@example.com`) {
  const person = { email, password: randomUUID() };
  await page.goto("/register");
  await page.getByLabel("Your name").fill("Test Owner");
  await page.getByLabel("Email").fill(person.email);
  await page.getByLabel("Password").fill(person.password);
  await page.getByRole("checkbox", { name: /I agree/ }).check();
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByRole("heading", { name: "Check your email" })).toBeVisible();
  await openEmailedLink(page, person.email, /confirm/i);
  await page.getByLabel("Password").fill(person.password);
  await page.getByRole("button").click();
  await expect(page.getByRole("heading", { name: "Set up your business" })).toBeVisible();
  return person;
}

async function createBusiness(page: Page, name: string) {
  await page.getByLabel("Business name").fill(name);
  await page.getByLabel("Starting point").selectOption({ label: "Cleaning services" });
  await page.getByRole("button", { name: "Create business" }).click();
  await expect(page.getByRole("heading", { name: "Set up your assistant" })).toBeVisible();
}

/** With the pretend payments, which ask for no card. */
async function subscribe(page: Page, plan: string) {
  await page.goto("/billing");
  await page.getByRole("button", { name: `Choose ${plan}` }).click();
  await page.getByRole("button", { name: "Go to payment" }).click();
  await expect(page.getByText("Thank you. Your plan has started.")).toBeVisible();
  await expect(page.getByRole("heading", { name: `${plan} plan` })).toBeVisible();
}

const addDemo = async (page: Page) => {
  await page.getByRole("button", { name: "Add the demo business" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
};

async function ask(page: Page, question: string) {
  await page.getByLabel("Your message").fill(question);
  await page.getByRole("button", { name: "Send" }).click();
  const log = page.getByRole("log");
  await expect(log).toHaveAttribute("aria-busy", "false");
  await expect(log.getByText(question, { exact: true })).toBeVisible();
  return (await log.innerText()).split(question).at(-1) ?? "";
}

test("an owner signs up, sets a price and hears it back, and nothing is made up", async ({ page }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await page.goto("/assistant/chat");
  await page.getByLabel("Your message").fill("Hello");
  await page.getByRole("button", { name: "Send" }).click();
  await expect(page.getByText(/Choose a plan under Subscription and Billing/)).toBeVisible();
  await subscribe(page, "Professional");

  await page.getByRole("link", { name: "My AI Assistant" }).click();
  await page.getByLabel("Assistant’s name").fill("Robin");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText(/This is Robin, an AI assistant/)).toBeVisible();

  await page.getByRole("link", { name: "Knowledge Base" }).click();
  await page.getByRole("button", { name: "Edit Standard home clean" }).click();
  await page.getByLabel("Pricing").selectOption({ label: "Fixed price" });
  await page.getByLabel("Price in US dollars").fill("120");
  await page.getByLabel("We offer this service").check();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("$120.00")).toBeVisible();

  await page.getByRole("link", { name: "My AI Assistant" }).click();
  await page.getByRole("link", { name: "Try it" }).click();
  await expect(page.getByText("Practice mode.")).toBeVisible();
  const price = await ask(page, "How much is a standard home clean?");
  expect(price).toContain("[MOCK]");
  expect(price).toContain("120.00 USD");
  expect(await ask(page, "How much is office cleaning?")).not.toMatch(/\d/);

  await page.reload();
  await expect(page.getByRole("log").getByText(/120\.00 USD/)).toBeVisible();
  await page.getByRole("link", { name: "Dashboard" }).click();
  await expect(page.getByText("From 1 service switched on")).toBeVisible();
  await expect(page.getByRole("link", { name: /How much is a standard home clean/ })).toBeVisible();
});

test("one business cannot reach another’s records", async ({ page, browser }) => {
  await signUp(page);
  await addDemo(page);
  const other = await newPage(browser);
  await signUp(other);
  await createBusiness(other, "Second Company");

  const get = async (from: Page, path: string, business: string) =>
    from.request.get(`/api/v1${path}`, { headers: { "X-Tenant-Id": business } });
  const idOf = async (who: Page) => ((await (await who.request.get("/api/v1/auth/me")).json()) as { businesses: { id: string }[] }).businesses[0]?.id ?? "";
  const [first, second] = [await idOf(page), await idOf(other)];
  for (const path of ["/business-profile", "/services", "/faqs", "/assistant", "/assistant/permissions", "/conversations", "/dashboard/summary"]) {
    expect((await get(page, path, first)).status(), path).toBe(200);
    expect((await get(other, path, first)).status(), path).toBe(404);
  }
  const services = await (await get(page, "/services", first)).json() as { id: string }[];
  const change = await other.request.patch(`/api/v1/services/${services[0]?.id}`, {
    headers: { "X-Tenant-Id": second, "X-Requested-With": "vea", Origin: new URL(other.url()).origin }, data: { name: "Taken over" },
  });
  expect(change.status()).toBe(404);
});

test("an owner changes plan, limits extra minutes, cancels and keeps the subscription", async ({ page }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Billing");
  await page.goto("/billing");
  await expect(page.getByText(/Practice payments/)).toBeVisible();
  await expect(page.getByText(/Choose a plan to start/)).toBeVisible();
  await subscribe(page, "Professional");
  await expect(page).toHaveURL(/\/billing$/);
  await page.goto("/new-business");
  await expect(page.getByText(/comes with the Executive and Premier plans/)).toBeVisible();
  await page.getByRole("link", { name: "See plans" }).click();

  await page.getByRole("button", { name: "Upgrade to Executive" }).click();
  await expect(page.getByText(/You pay \$(69|70)\.\d\d now for the rest of this period, then \$129\.99 a month/)).toBeVisible();
  await page.getByRole("button", { name: "Pay and upgrade" }).click();
  await expect(page.getByRole("heading", { name: "Executive plan" })).toBeVisible();
  await page.goto("/new-business");
  await expect(page.getByLabel("Business name")).toBeVisible();
  await page.goto("/billing");

  await page.getByRole("button", { name: "Move down to Essential" }).click();
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText(/You move to Essential on/)).toBeVisible();
  await page.getByRole("button", { name: "Keep Executive" }).click();
  await page.getByRole("button", { name: "Confirm" }).click();
  await expect(page.getByText(/It renews on/)).toBeVisible();

  await page.getByLabel("Extra minutes allowed each period").fill("50");
  await expect(page.getByText(/at most \$17\.50 a period/)).toBeVisible();
  await page.getByRole("button", { name: "Save limit" }).click();
  await page.reload();
  await expect(page.getByLabel("Extra minutes allowed each period")).toHaveValue("50");

  await page.getByRole("button", { name: "Cancel subscription" }).click();
  await page.getByRole("button", { name: "Cancel at the end of the period" }).click();
  await expect(page.getByText(/and won’t renew/)).toBeVisible();
  for (const theme of ["light", "dark"]) {
    await page.evaluate((value) => localStorage.setItem("vea-theme", value), theme);
    await page.reload();
    await expect(page.getByRole("button", { name: "Keep my subscription" })).toBeVisible();
    for (const width of [375, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width} px, ${theme}`).toBe(width);
    }
  }
  await page.getByRole("button", { name: "Keep my subscription" }).click();
  await expect(page.getByText(/It renews on/)).toBeVisible();
});

test("resetting the password signs out other devices", async ({ page, browser }) => {
  const { email } = await signUp(page);
  await addDemo(page);
  const elsewhere = await newPage(browser);
  await elsewhere.goto("/forgot-password");
  await elsewhere.getByLabel("Email").fill(email);
  await elsewhere.getByRole("button").click();
  await openEmailedLink(elsewhere, email, /reset|password/i);
  const password = randomUUID();
  await elsewhere.getByLabel("New password").fill(password);
  await elsewhere.getByRole("button", { name: "Change password" }).click();
  await expect(elsewhere.getByRole("button", { name: /Sign in/ }).or(elsewhere.getByRole("link", { name: /Sign in/ })).first()).toBeVisible();

  await page.reload();
  await page.getByRole("link", { name: "Sign in" }).first().click(); // from the public home page
  await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
});

/** What an authenticator app shows for this key, `later` steps of 30 seconds from now. */
function appCode(key: string, later = 0) {
  const bits = [...key.replaceAll(" ", "")].map((c) => "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567".indexOf(c).toString(2).padStart(5, "0")).join("");
  const counter = Buffer.alloc(8);
  counter.writeBigUInt64BE(BigInt(Math.floor(Date.now() / 30_000) + later));
  const mac = createHmac("sha1", Buffer.from((bits.match(/.{8}/g) ?? []).map((b) => parseInt(b, 2)))).update(counter).digest();
  return String((mac.readUInt32BE((mac.at(-1) ?? 0) & 15) & 0x7fffffff) % 1_000_000).padStart(6, "0");
}

async function signIn(page: Page, email: string, password: string) {
  await page.goto("/login");
  await page.getByLabel("Email").fill(email);
  await page.getByLabel("Password").fill(password);
  await page.getByRole("button", { name: "Sign in" }).click();
}

test("a person turns on two-step sign-in, changes password and address, and signs in with a code", async ({ page, browser }) => {
  const { email, password } = await signUp(page);
  await addDemo(page);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Turn on two-step sign-in" }).click();
  await page.getByLabel("Current password").fill(password);
  await page.getByRole("button", { name: "Continue" }).click();
  await expect(page.getByRole("img", { name: /QR code/ })).toBeVisible();
  const key = await page.locator(".font-mono").innerText();
  await page.getByLabel("6-digit code from the app").fill(appCode(key, -1));
  await page.getByRole("button", { name: "Turn on" }).click();
  const list = page.getByRole("list", { name: "Recovery codes" }).getByRole("listitem");
  await expect(list).toHaveCount(10);
  const codes = await list.allInnerTexts();
  await page.getByRole("button", { name: "I’ve saved them" }).click();
  await expect(page.getByText("10 recovery codes left.")).toBeVisible();

  const elsewhere = await newPage(browser);
  await signIn(elsewhere, email, password);
  await elsewhere.getByLabel("Code").fill(appCode(key));
  await elsewhere.getByRole("button", { name: "Sign in" }).click();
  await expect(elsewhere.getByRole("heading", { name: "Dashboard" })).toBeVisible();

  const changed = randomUUID();
  await page.getByRole("button", { name: "Change password" }).click();
  await page.getByLabel("Current password").fill(password);
  await page.getByLabel(/Code from your authenticator app/).fill(codes[0] ?? "");
  await page.getByLabel("New password").fill(changed);
  await page.getByRole("button", { name: "Save new password" }).click();
  await expect(page.getByText("Password changed. Your other devices were signed out.")).toBeVisible();
  await elsewhere.goto("/calls");
  await expect(elsewhere.getByRole("heading", { name: "Sign in" })).toBeVisible();

  const address = `${randomUUID()}@example.com`;
  await page.getByRole("button", { name: "Change email address" }).click();
  await page.getByLabel("New email address").fill(address);
  await page.getByLabel("Current password").fill(changed);
  await page.getByLabel(/Code from your authenticator app/).fill(codes[1] ?? "");
  await page.getByRole("button", { name: "Send the link" }).click();
  await expect(page.getByText(/We sent a link to/)).toBeVisible();
  await openEmailedLink(page, address, /new email/i);
  await page.getByLabel("Password").fill(changed);
  await page.getByRole("button", { name: "Change my address" }).click();
  await expect(page.getByRole("heading", { name: "Your email address is changed" })).toBeVisible();

  await signIn(elsewhere, address, changed);
  await elsewhere.getByLabel("Code").fill((codes[2] ?? "").toLowerCase());
  await elsewhere.getByRole("button", { name: "Sign in" }).click();
  await expect(elsewhere.getByRole("heading", { name: "Call History" })).toBeVisible(); // the page it was asked for before
});

test("a colleague joins from an email, and once removed loses access at once on every device", async ({ page, browser }) => {
  await signUp(page);
  const name = `Harbor ${randomUUID().slice(0, 8)}`;
  await createBusiness(page, name);
  await page.goto("/settings/team");
  await expect(page.getByText(/Inviting colleagues comes with the Professional, Executive and Premier plans/)).toBeVisible();
  await subscribe(page, "Professional");
  await page.goto("/settings/team");
  const email = `${randomUUID()}@example.com`;
  await page.getByLabel("Their email address").fill(email);
  await page.getByLabel("Role", { exact: true }).selectOption("admin");
  await page.getByRole("button", { name: "Send invitation" }).click();
  await expect(page.getByText(`Invitation sent to ${email}.`)).toBeVisible();

  const laptop = await newPage(browser);
  const password = randomUUID();
  await openEmailedLink(laptop, email, /invited/i);
  await expect(laptop.getByRole("heading", { name: `Join ${name}` })).toBeVisible();
  await laptop.getByLabel("Your name").fill("Sam Field");
  await laptop.getByLabel("Choose a password").fill(password);
  await laptop.getByRole("checkbox", { name: /I agree/ }).check();
  await laptop.getByRole("button", { name: "Create account and join" }).click();
  await expect(laptop.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  const phone = await newPage(browser);
  await signIn(phone, email, password);
  await expect(phone.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await laptop.goto("/customers");
  await expect(laptop.getByRole("heading", { name: "Customers", level: 1 })).toBeVisible();

  await page.reload();
  await page.getByRole("button", { name: "Remove Sam Field" }).click();
  await page.getByRole("button", { name: "Take away access" }).click();
  await expect(page.getByText(email)).toHaveCount(0);
  for (const device of [laptop, phone]) {
    await device.goto("/customers");
    await expect(device.getByRole("heading", { name: "You don’t have a business open to you" })).toBeVisible();
    await expect(device.getByText(name)).toHaveCount(0);
  }
});

test("an owner downloads everything, deletes the business, keeps it, and deletes the account", async ({ page, browser }) => {
  const { email, password } = await signUp(page);
  await addDemo(page);
  await page.goto("/settings");
  await page.getByRole("button", { name: "Download everything" }).click();
  await page.getByLabel("Current password").fill(password);
  const saving = page.waitForEvent("download");
  await page.getByRole("button", { name: "Download", exact: true }).click();
  const file = await saving;
  expect(file.suggestedFilename()).toBe("business-records.zip");
  const list = execFileSync("unzip", ["-l", await file.path()]).toString();
  for (const name of ["README.txt", "team.csv", "customers.csv", "services.csv"]) expect(list).toContain(name);

  await page.getByRole("button", { name: "Delete your account" }).click();
  await page.getByLabel("Current password").fill(password);
  await page.getByRole("button", { name: "Delete my account" }).click();
  await expect(page.getByText(/You are the only owner of Bright Harbor Cleaning/)).toBeVisible();
  await page.getByRole("button", { name: "Go back" }).click();

  const remove = async () => {
    await page.getByRole("button", { name: "Delete this business" }).click();
    await page.getByLabel("Current password").fill(password);
    await page.getByRole("button", { name: "Delete Bright Harbor Cleaning" }).click();
    await expect(page.getByRole("heading", { name: "Bright Harbor Cleaning is being deleted" })).toBeVisible();
  };
  await remove();
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await page.reload(); // the theme is chosen as the page loads
    await expect(page.getByRole("button", { name: "Keep this business" })).toBeVisible();
    for (const width of [375, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${colorScheme} at ${width} px`).toBe(width);
    }
  }
  await page.getByRole("button", { name: "Keep this business" }).click();
  await expect(page.getByRole("heading", { name: "Settings" })).toBeVisible();
  await remove();
  await page.getByRole("button", { name: "Delete your account" }).click();
  await page.getByLabel("Current password").fill(password);
  await page.getByRole("button", { name: "Delete my account" }).click();
  await expect(page.getByRole("heading", { name: /is being deleted/ })).toHaveCount(0);

  const elsewhere = await newPage(browser);
  await signIn(elsewhere, email, password);
  await expect(elsewhere.getByRole("alert")).not.toBeEmpty();
});

test("a visitor reads the home page, sees the prices and goes to sign up", async ({ page }) => {
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => { if (message.type() === "error" && !message.text().includes("401")) problems.push(message.text()); });
  await page.goto("/");
  await expect(page).toHaveTitle("Executive Assistant");
  for (const theme of ["light", "dark"]) {
    await page.evaluate((value) => localStorage.setItem("vea-theme", value), theme);
    await page.reload();
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    await expect(page.getByText("$249.99")).toBeVisible();
    for (const image of await page.getByRole("img").all()) {
      await image.scrollIntoViewIfNeeded();
      await expect.poll(() => image.evaluate((i: HTMLImageElement) => i.naturalWidth)).toBeGreaterThan(1000);
    }
    for (const width of [320, 375, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${width} px, ${theme}`).toBe(width);
    }
  }
  await page.getByRole("link", { name: "See prices" }).click();
  await expect(page.getByRole("heading", { name: "Prices", exact: true })).toBeInViewport();
  await page.getByRole("link", { name: "Create an account" }).first().click();
  await expect(page.getByRole("heading", { name: "Create your account" })).toBeVisible();
  expect(problems).toEqual([]);
});

test("a visitor reads the terms and who runs the site, and the first email says it too", async ({ page }) => {
  await page.goto("/");
  await page.getByRole("contentinfo").getByRole("link", { name: "Terms" }).click();
  await expect(page.getByRole("heading", { name: "Terms of service", level: 1 })).toBeVisible();
  await expect(page.getByText(/This may change before the service opens/)).toBeVisible();
  await expect(page.getByText(/These are the terms between you and Example Company/)).toBeVisible();
  await page.getByRole("contentinfo").getByRole("link", { name: "Contact" }).click();
  await expect(page.getByRole("link", { name: "help@example.com" })).toBeVisible();
  const { email } = await signUp(page);
  const messages = await (await page.request.get("/api/v1/dev/outbox")).json() as { to: string; text: string }[];
  expect(messages.find((m) => m.to === email)?.text).toContain("Example Company");
});

test("a customer pays an invoice from its link, and it is marked paid", async ({ page, browser }) => {
  page.on("dialog", (dialog) => void dialog.accept());
  await signUp(page);
  await addDemo(page);
  await page.goto("/settings/payments");
  await expect(page.getByText("Not connected")).toBeVisible();
  await page.getByRole("button", { name: "Connect Stripe" }).click();
  await expect(page.getByText("On: customers can pay by card")).toBeVisible();
  await expect(page.getByText(/no real money is taken/)).toBeVisible();

  const invoice = await page.evaluate(async () => {
    const me = await (await fetch("/api/v1/auth/me")).json() as { businesses: { id: string }[] };
    const headers = { "Content-Type": "application/json", "X-Requested-With": "vea", "X-Tenant-Id": me.businesses[0]?.id ?? "" };
    const post = async (path: string, body: object) => await (await fetch(`/api/v1/${path}`, { method: "POST", headers, body: JSON.stringify(body) })).json() as { id: string };
    const customer = await post("customers", { display_name: "Avery Example", email: "avery@example.com" });
    const lines = [{ description: "Window clean", quantity: "1", unit_price_cents: 8550 }];
    return (await post("documents", { kind: "invoice", customer_id: customer.id, lines })).id;
  });
  await page.goto(`/quotes/${invoice}`);
  await page.getByLabel(/I’ve checked the price/).check();
  await page.getByRole("button", { name: "Issue invoice" }).click();
  await expect(page.getByRole("button", { name: "Copy payment link" })).toBeVisible();
  await page.getByRole("button", { name: "Send invoice" }).click();

  const customer = await newPage(browser);
  await openEmailedLink(customer, "avery@example.com", /invoice/i);
  await expect(customer.getByRole("heading", { name: "Bright Harbor Cleaning" })).toBeVisible();
  await customer.getByRole("button", { name: "Pay $85.50 by card" }).click();
  await expect(customer.getByText("Paid. Thank you.")).toBeVisible();

  await page.reload();
  await expect(page.getByText("Paid by card").first()).toBeVisible();
  await expect(page.getByText(/\$85\.50 paid by card/)).toBeVisible();
  await expect(page.getByText(/\$0\.86 site fee/)).toBeVisible();
  await page.getByRole("link", { name: "Dashboard" }).click();
  await expect(page.getByText("Test payments, last 30 days")).toBeVisible();
  await expect(page.getByText("$85.50")).toBeVisible();
});

test("an owner sets up an automation, and what happens next is done and shown", async ({ page }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await subscribe(page, "Professional");
  await page.goto("/automations");
  await expect(page.getByText("Automations come with the Executive and Premier plans.")).toBeVisible();
  await expect(page.getByRole("button", { name: "Start from nothing" })).toHaveCount(0);
  await page.goto("/billing");
  await page.getByRole("button", { name: "Upgrade to Executive" }).click();
  await page.getByRole("button", { name: "Pay and upgrade" }).click();
  await expect(page.getByRole("heading", { name: "Executive plan" })).toBeVisible();
  await page.goto("/automations");
  await page.getByRole("button", { name: "Start from nothing" }).click();
  await page.getByLabel("Name").fill("Welcome call");
  await page.getByLabel("When").selectOption({ label: "You add a customer" });
  await page.getByLabel("Do this").selectOption({ label: "Add a task" });
  await page.getByLabel("Task", { exact: true }).fill("Ring {customer_name}");
  await page.getByRole("button", { name: "Add automation" }).click();
  await expect(page.getByText("You add a customer. Adds the task “Ring {customer_name}”.")).toBeVisible();
  await page.goto("/customers");
  await page.getByRole("button", { name: "Add a customer" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Dana Whitfield");
  await page.getByRole("button", { name: "Add customer" }).click();
  await expect(async () => {
    await page.goto("/tasks");
    await expect(page.getByText("Ring Dana Whitfield")).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 20_000 });
  await expect(page.getByText("Added by an automation")).toBeVisible();
  await page.goto("/automations");
  await expect(page.getByText("Done", { exact: true })).toBeVisible();
});

test("an owner orders supplies by email and by phone, and nothing leaves before a yes", async ({ page }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await subscribe(page, "Executive");
  await page.goto("/settings/business");
  await page.getByLabel("Email", { exact: true }).fill("hello@example.com");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Saved")).toBeVisible();
  const paper = `${randomUUID()}@example.com`;
  await page.goto("/supplies");
  await page.getByRole("button", { name: "Add a supplier" }).click();
  await page.getByLabel("Supplier", { exact: true }).fill("Harbor Paper");
  await page.getByLabel("Their email").fill(paper);
  await page.getByRole("button", { name: "Add supplier" }).click();
  await page.getByRole("button", { name: "Add something you buy from Harbor Paper" }).click();
  await page.getByLabel("What you buy", { exact: true }).fill("Paper towels");
  await page.getByLabel("Unit").fill("cases");
  await page.getByLabel("Needed again").selectOption({ label: "Every so many months" });
  await page.getByLabel("Prepare the next order on").fill("2099-01-31");
  await page.getByRole("button", { name: "Add it" }).click();
  await expect(page.getByText("1 cases, every month. Next: January 31, 2099")).toBeVisible();
  await page.getByRole("button", { name: "Prepare an order to Harbor Paper" }).click();
  await page.getByLabel("Quantity 1").fill("3");
  await page.getByRole("button", { name: "Save the order" }).click();
  await page.getByText("Read the email").click();
  await expect(page.getByText("- Paper towels: 3 cases")).toBeVisible();
  const sent = async () => (await (await page.request.get("/api/v1/dev/outbox")).json() as { to: string; text: string }[]).filter((m) => m.to === paper);
  expect(await sent()).toHaveLength(0);
  await page.goto("/");
  await page.getByRole("link", { name: "1 supply order" }).click();
  await page.getByRole("button", { name: "Approve and send" }).click();
  await expect(page.getByText("Ordered", { exact: true })).toBeVisible({ timeout: 20_000 });
  const [email, ...more] = await sent();
  expect(more).toHaveLength(0);
  expect(email?.text).toContain("- Paper towels: 3 cases");

  await page.getByRole("button", { name: "Add a supplier" }).click();
  await page.getByLabel("Supplier", { exact: true }).fill("Clear Windows");
  await page.getByLabel("How you order").selectOption({ label: "By phone: you call them" });
  await page.getByLabel("Their phone").fill("312 555 0177");
  await page.getByRole("button", { name: "Add supplier" }).click();
  await page.getByRole("button", { name: "Prepare an order to Clear Windows" }).click();
  await page.getByLabel("Item 1").fill("Window cleaning");
  await page.getByRole("button", { name: "Save the order" }).click();
  await expect(page.getByRole("link", { name: "(312) 555-0177" })).toHaveCount(2);
  await page.getByRole("button", { name: "I’ve placed this order" }).click();
  await expect(page.getByText("Ordered", { exact: true })).toHaveCount(2);
});

test("an owner connects QuickBooks and Zapier, and the key opens that business until it is ended", async ({ browser, request }) => {
  const page = await newPage(browser);
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await subscribe(page, "Executive");
  await page.goto("/integrations");
  const books = page.getByRole("region", { name: "QuickBooks Online" });
  await expect(books.getByText(/practice QuickBooks, not a real one/)).toBeVisible();
  await books.getByRole("button", { name: "Connect QuickBooks" }).click();
  await expect(page.getByText(/QuickBooks is connected/)).toBeVisible();
  await expect(books.getByText("Practice company (not real)")).toBeVisible();

  const zapier = page.getByRole("region", { name: "Zapier" });
  await zapier.getByRole("button", { name: "Connect Zapier" }).click();
  const key = await zapier.locator("code").innerText();
  const headers = { Authorization: `Bearer ${key}` };
  expect((await (await request.get("/api/v1/zapier/me", { headers })).json() as { name: string }).name).toBe("Harbor Test Cleaning");
  const added = await request.post("/api/v1/zapier/customers", { headers, data: { name: "Dana From Zapier", email: "dana@example.com" } });
  expect(added.status()).toBe(201);
  const { id } = await added.json() as { id: string };
  await page.reload();
  await expect(zapier.getByText("Connected", { exact: true })).toBeVisible();
  await expect(page.getByText(key)).toHaveCount(0);

  const made = await page.evaluate(async (customer) => {
    const [business] = (await (await fetch("/api/v1/auth/me")).json() as { businesses: [{ id: string }] }).businesses;
    const response = await fetch("/api/v1/documents", {
      method: "POST", headers: { "Content-Type": "application/json", "X-Tenant-Id": business.id, "X-Requested-With": "vea" },
      body: JSON.stringify({ kind: "invoice", customer_id: customer, lines: [{ description: "Windows", quantity: "1", unit_price_cents: 5000 }] }),
    });
    return (await response.json() as { id: string }).id;
  }, id);
  await page.goto(`/quotes/${made}`);
  page.on("dialog", (dialog) => void dialog.accept());
  await page.getByLabel(/I’ve checked the price/).check();
  await page.getByRole("button", { name: "Issue invoice" }).click();
  await expect(page.getByText("INV-0001").first()).toBeVisible();
  await expect(async () => {
    await page.goto("/integrations");
    await expect(books.getByText(/Last sent/)).toBeVisible({ timeout: 1000 });
  }).toPass({ timeout: 20_000 });
  await expect(books.getByText(/need a look|needs a look/)).toHaveCount(0);

  await books.getByRole("button", { name: "Disconnect QuickBooks" }).click();
  await expect(books.getByText("Not connected")).toBeVisible();
  await zapier.getByRole("button", { name: "Disconnect Zapier" }).click();
  await expect(zapier.getByText("Not connected")).toBeVisible();
  expect((await request.get("/api/v1/zapier/me", { headers })).status()).toBe(401);
});

/** Says what Resend would when this person's newsletter came back. The key is the one in backend/tests/serve.py. */
async function reportBounce(page: Page, email: string) {
  const messages = await (await page.request.get("/api/v1/dev/outbox")).json() as { to: string; labels: Record<string, string> }[];
  const tags = messages.find((m) => m.to === email && m.labels.newsletter_send)?.labels;
  const data = JSON.stringify({ type: "email.bounced", data: { tags, bounce: { type: "Permanent", subType: "General" } } });
  const at = String(Math.floor(Date.now() / 1000));
  const signature = createHmac("sha256", "only for browser tests").update(`msg_1.${at}.${data}`).digest("base64");
  const response = await page.request.post("/api/v1/webhooks/resend", {
    data, headers: { "content-type": "application/json", "svix-id": "msg_1", "svix-timestamp": at, "svix-signature": `v1,${signature}` },
  });
  expect(response.status()).toBe(204);
}

test("an owner sends a newsletter to who agreed, and a reader unsubscribes", async ({ page, browser }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await subscribe(page, "Professional");
  await page.goto("/settings/business");
  for (const [label, value] of [["Street address", "1 Harbor Way"], ["City", "Chicago"], ["State or region", "IL"], ["Postal code", "60601"]] as const)
    await page.getByLabel(label).fill(value);
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Saved")).toBeVisible();
  const reader = `${randomUUID()}@example.com`;
  await page.goto("/customers");
  await page.getByRole("button", { name: "Add a customer" }).click();
  await page.getByLabel("Name", { exact: true }).fill("Dana Whitfield");
  await page.getByLabel(/^Email/).fill(reader);
  await page.getByRole("button", { name: "Add customer" }).click();
  await expect(page.getByText("Hasn’t agreed")).toBeVisible();
  await page.getByLabel("How they agreed").fill("In person");
  await page.getByLabel(/This person agreed/).check();
  await page.getByRole("button", { name: "Add to the list" }).click();
  await expect(page.getByText(/Agreed .*: In person/)).toBeVisible();

  await page.goto("/newsletters");
  await page.getByRole("button", { name: "Make a flyer" }).click();
  await page.getByLabel("Let your assistant draft it").fill("Spring cleaning");
  await page.getByRole("button", { name: "Draft it for me" }).click();
  await expect(page.getByLabel("Message")).not.toHaveValue("");
  await page.getByLabel("Email subject").fill("Spring news");
  await page.getByLabel("Heading").fill("Spring is here");
  await page.getByRole("button", { name: "Save draft" }).click();
  await page.getByLabel("Add a picture").setInputFiles({ name: "window.png", mimeType: "image/png", buffer: await page.screenshot() });
  await page.getByLabel("What does it show?").fill("A clean window");
  await page.getByRole("button", { name: "Use this picture" }).click();
  await expect(page.getByText("It shows: A clean window")).toBeVisible();
  await expect(page.frameLocator("iframe").getByText("Spring is here")).toBeVisible();
  // The page's own security rules apply to the preview, and mustn't hide its picture.
  const shown = page.frameLocator("iframe").getByAltText("A clean window");
  await expect.poll(async () => (await shown.boundingBox())?.height ?? 0).toBeGreaterThan(100);
  await page.getByRole("button", { name: "Send to 1 person" }).click();
  await page.getByRole("button", { name: "Yes, send to 1 person" }).click();
  await expect(page.getByText(/Sent to 1 person/)).toBeVisible({ timeout: 20_000 });

  const other = await newPage(browser);
  await openEmailedLink(other, reader, /Spring news/);
  await other.getByRole("button", { name: "Unsubscribe" }).click();
  await expect(other.getByRole("heading", { name: "You’re unsubscribed" })).toBeVisible();
  await page.goto("/newsletters");
  await expect(page.getByText("1 of 1,000 emails used this period")).toBeVisible();
  await expect(page.getByText(/Unsubscribed .*Only they can undo this/)).toBeVisible();

  await other.getByRole("button", { name: "Get them again" }).click();
  await expect(other.getByRole("button", { name: "Unsubscribe" })).toBeVisible();
  await reportBounce(page, reader);
  await page.reload();
  await expect(page.getByText(/emails to this address come back/)).toBeVisible();
});

test("an owner has a customer called: only one who agreed, never to sell, and after a yes", async ({ browser }) => {
  const page = await newPage(browser);
  await signUp(page);
  await createBusiness(page, "Harbor Test Cleaning");
  await subscribe(page, "Premier");
  await page.goto("/customers");
  await page.getByRole("button", { name: "Add a customer" }).click();
  await page.getByLabel("Name").fill("Dana Reyes");
  await page.getByLabel(/^Phone/).fill("(312) 555-0177");
  await page.getByRole("button", { name: "Add customer" }).click();
  await expect(page.getByText("Dana Reyes").first()).toBeVisible();

  await page.goto("/outbound");
  await expect(page.getByText(/needs a phone number of its own first/)).toBeVisible();
  const me = await (await page.request.get("/api/v1/auth/me")).json() as { businesses: { id: string }[] };
  execFileSync("uv", ["run", "python", "-m", "tests.give_number", me.businesses[0]?.id ?? ""], { cwd: "../backend" });
  await page.reload();
  await expect(page.getByText(/\[MOCK\] This is a practice line/)).toBeVisible();
  await expect(page.getByText("Hasn’t agreed")).toBeVisible();
  await expect(page.getByRole("button", { name: /Prepare a call/ })).toHaveCount(0);

  await page.getByRole("button", { name: "Record that Dana Reyes agreed" }).click();
  await page.getByLabel("How they agreed").fill("On the service form");
  await page.getByLabel("Where they are").selectOption({ label: "Chicago" });
  await page.getByLabel(/They agreed to calls from an AI/).check();
  await page.getByRole("button", { name: "Save", exact: true }).click();

  await page.getByRole("button", { name: "Prepare a call to Dana Reyes" }).click();
  await page.getByLabel("Why call them").selectOption({ label: "Ask for missing information or documents" });
  await page.getByLabel("What should it ask or tell them?").fill("Tell them about our spring sale.");
  await page.getByLabel(/doesn’t sell/).check();
  await page.getByRole("button", { name: "Prepare for approval" }).click();
  await expect(page.getByText(/looks like selling/)).toBeVisible();
  await page.getByLabel("What should it ask or tell them?").fill("Ask for the signed access form.");
  await page.getByRole("button", { name: "Prepare for approval" }).click();
  await expect(page.getByText(/Am I speaking with Dana Reyes\?/)).toBeVisible();

  await page.goto("/");
  await page.getByRole("link", { name: "1 call to a customer" }).click();
  await page.getByRole("button", { name: "Approve the call to Dana Reyes" }).click();
  await expect(page.getByText("No calls are waiting.")).toBeVisible();
  // At once, or when calling hours next open where they are: that depends on when this runs.
  await expect(page.getByText(/^Calling|Will be called/).first()).toBeVisible();
});

test("every page fits a phone, a tablet and a desktop in both themes", async ({ page }) => {
  test.slow();
  const problems: string[] = [];
  page.on("pageerror", (error) => problems.push(error.message));
  page.on("console", (message) => { if (message.type() === "error" && !message.text().includes("401")) problems.push(message.text()); });
  await signUp(page);
  await addDemo(page);
  await page.goto("/assistant/chat");
  await ask(page, "Do you bring your own supplies, and could somebody come every second Thursday afternoon from January?");
  const pages = ["/", "/assistant", "/assistant/permissions", "/assistant/chat", "/knowledge", "/knowledge/faqs",
    "/settings", "/settings/team", "/settings/business", "/settings/hours", "/settings/payments", "/automations", "/supplies", "/outbound", "/integrations", "/newsletters", "/unsubscribe", "/terms", "/privacy", "/refunds", "/contact", "/calls", "/pay", "/new-business"];
  for (const theme of ["light", "dark"]) {
    await page.evaluate((value) => localStorage.setItem("vea-theme", value), theme);
    for (const path of pages) {
      await page.goto(path);
      await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
      await expect(page.getByText("Loading…")).toHaveCount(0);
      expect(await page.evaluate(() => document.documentElement.dataset.theme)).toBe(theme);
      for (const width of [375, 768, 1440]) {
        await page.setViewportSize({ width, height: 900 });
        expect(await page.evaluate(() => document.documentElement.scrollWidth), `${path} at ${width} px, ${theme}`).toBe(width);
      }
    }
  }
  expect(problems).toEqual([]);
});

/** The authenticator app's code for the current half minute. */
test("only the operator opens the admin page, and what they do is logged", async ({ page, browser }) => {
  const owner = await newPage(browser);
  await signUp(owner);
  const name = `Harbor ${randomUUID().slice(0, 8)}`;
  await createBusiness(owner, name);
  await expect(owner.getByRole("link", { name: "Site administration" })).toHaveCount(0);
  await owner.goto("/admin");
  await expect(owner.getByRole("heading", { name: "Page not found" })).toBeVisible();

  const { password } = await signUp(page, process.env.E2E_OPERATOR_EMAIL);
  await addDemo(page);
  await page.getByRole("link", { name: "Site administration" }).click();
  await page.getByLabel("Password").fill(password);
  await page.getByLabel("6-digit code").fill(appCode(process.env.E2E_OPERATOR_KEY ?? ""));
  await page.getByRole("button", { name: "Open the admin page" }).click();

  await page.getByLabel("Find a business").fill(name);
  await page.getByRole("button", { name }).click();
  await page.getByLabel("Reason", { exact: true }).fill("Trying the admin page");
  await page.getByRole("button", { name: "Continue" }).click();
  await page.getByLabel("Plan", { exact: true }).selectOption({ label: "Executive, $129.99 a month" });
  await page.getByRole("button", { name: "Change plan" }).click();
  await expect(page.getByText("0 of 300")).toBeVisible();
  await owner.goto("/billing");
  await expect(owner.getByRole("heading", { name: "Executive plan" })).toBeVisible();

  // Suspended, it closes for its owner at once, wherever they are.
  await page.getByRole("button", { name: "Suspend", exact: true }).click();
  await page.getByLabel("Why it is being suspended").fill("Trying a suspension");
  await page.getByRole("button", { name: "Suspend now" }).click();
  await expect(page.getByRole("heading", { name: /^Suspended since/ })).toBeVisible();
  await owner.getByRole("link", { name: "Customers" }).click();
  await expect(owner.getByRole("heading", { name: `${name} is suspended` })).toBeVisible();
  await page.getByRole("button", { name: "Reinstate", exact: true }).click();
  await page.getByLabel("Why it may work again").fill("The trial is over");
  await page.getByRole("button", { name: "Reinstate now" }).click();
  await expect(page.getByRole("heading", { name: "Suspend this business" })).toBeVisible();
  await owner.reload();
  await expect(owner.getByRole("heading", { name: "Customers" })).toBeVisible();

  for (const [section, words] of [["Plans", "Premier"], ["Access log", `Moved ${name} from no plan to Executive`]] as const) {
    await page.getByRole("button", { name: section }).click();
    await expect(page.getByText(words).first()).toBeVisible();
    for (const width of [375, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${section} at ${width} px`).toBe(width);
    }
  }

  // What a plan includes is changed here, and holds at once for a business already on it.
  await page.getByRole("button", { name: "Plans", exact: true }).click();
  const change = async (emails: string, automations: boolean) => {
    await page.getByRole("button", { name: "Edit Executive" }).click();
    await page.getByLabel("Newsletter emails a month").fill(emails);
    await page.getByLabel("Automations").setChecked(automations);
    await page.getByLabel("Reason for the change").fill("Trying the plan settings");
    await page.getByRole("button", { name: "Save plan" }).click();
    await expect(page.getByRole("button", { name: "Edit Executive" })).toBeVisible();
  };
  await change("5,250", false);
  await owner.goto("/automations");
  await expect(owner.getByText("Automations come with the Premier plan.")).toBeVisible();
  await owner.goto("/newsletters");
  await expect(owner.getByText(/5,250/)).toBeVisible();
  await change("5000", true); // the plans are shared by every test
  await owner.goto("/automations");
  await expect(owner.getByRole("button", { name: "Start from nothing" })).toBeVisible();
  await page.getByRole("button", { name: "Access log" }).click();
  await expect(page.getByText("Changed the Executive plan: newsletter emails from 5,000 to 5,250, Automations taken away").first()).toBeVisible();
  await page.getByRole("button", { name: "Lock now" }).click();
  await expect(page.getByRole("heading", { name: "Confirm it’s you" })).toBeVisible();
});

test("a new owner sets everything up on one page, picks a number and finishes", async ({ page }) => {
  await signUp(page);
  await createBusiness(page, "Harbor Setup");
  const step = (name: RegExp) => page.getByRole("button", { name });
  await expect(page.getByText("3 of 16 steps done")).toBeVisible();
  await expect(step(/Describe your business/)).toHaveAttribute("aria-expanded", "true");

  await page.getByLabel("What the business does").fill("We clean homes.");
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("Give a phone number or an email address.")).toBeVisible();
  await page.getByLabel("Email", { exact: true }).fill("hello@example.com");
  await page.getByRole("button", { name: "Save changes" }).click();
  await page.getByRole("button", { name: "Next step" }).click();

  await page.getByLabel("Assistant’s name").fill("Robin");
  await page.getByRole("button", { name: "Save and continue" }).click();
  await expect(step(/Choose its voice/)).toBeFocused();
  // The recordings really play, here and when one takes over from the other.
  for (const voice of ["female", "male"]) {
    await page.getByRole("button", { name: `Hear the ${voice} voice` }).click();
    await expect.poll(() => page.locator("audio").evaluate((a: HTMLAudioElement) => (a.paused ? "" : a.currentTime > 0.2 && a.src))).toContain(`/${voice}-`);
    await expect(page.getByRole("button", { name: "Stop" })).toHaveCount(1);
  }
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page.getByRole("button", { name: "Hear the male voice" })).toBeVisible();
  await page.getByLabel("Voice", { exact: true }).selectOption({ label: "Male" });
  await page.getByRole("button", { name: "Save and continue" }).click();

  await page.getByRole("button", { name: "Start with Monday to Friday, 9 to 5" }).click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await page.getByRole("button", { name: "Next step" }).click();

  await page.getByRole("button", { name: "Edit Standard home clean" }).click();
  await page.getByLabel("Pricing").selectOption({ label: "Fixed price" });
  await page.getByLabel("Price in US dollars").fill("120");
  await page.getByLabel("We offer this service").check();
  await page.getByRole("button", { name: "Save changes" }).click();
  await page.getByRole("button", { name: "Next step" }).click();

  await page.getByRole("button", { name: /^Edit Do / }).first().click();
  await page.getByLabel("Answer").fill("Yes, we bring everything.");
  await page.getByRole("button", { name: "Save changes" }).click();
  await page.getByRole("button", { name: "Next step" }).click();
  await page.getByRole("button", { name: "This is right" }).click();

  // Away to pay, and back.
  await expect(step(/Choose a plan/)).toBeFocused();
  await subscribe(page, "Professional");
  await expect(page.getByText("Setting up: 11 of 16 steps done.")).toBeVisible();
  await page.getByRole("link", { name: "Continue setting up" }).click();

  await expect(step(/Get a phone number/)).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByText(/Practice numbers/)).toBeVisible();
  await page.getByLabel("Area code").fill("312");
  await page.getByRole("button", { name: "Find numbers" }).click();
  await page.getByRole("list", { name: "Numbers you can have" }).getByRole("button").first().click();
  await page.getByRole("button", { name: "Use this number" }).click();
  await expect(page.getByText(/Your assistant answers \(312\) 555-01/)).toBeVisible({ timeout: 15_000 });
  await page.getByRole("button", { name: "Next step" }).click();

  await expect(page.getByText("Waiting for your call.")).toBeVisible();
  for (const later of [/Make a test call/, /Check emails/, /Connect your calendar/]) {
    await expect(step(later)).toHaveAttribute("aria-expanded", "true");
    await page.getByRole("button", { name: "Do this later" }).click();
  }
  await expect(page.getByText("You can come back to these whenever you like:")).toBeVisible();
  for (const colorScheme of ["light", "dark"] as const) {
    await page.emulateMedia({ colorScheme });
    await page.reload();
    await expect(page.getByRole("button", { name: "Finish setting up" })).toBeVisible();
    for (const width of [375, 768, 1440]) {
      await page.setViewportSize({ width, height: 900 });
      expect(await page.evaluate(() => document.documentElement.scrollWidth), `${colorScheme} at ${width} px`).toBe(width);
    }
  }
  await page.getByRole("button", { name: "Finish setting up" }).click();
  await expect(page.getByRole("heading", { name: "Dashboard" })).toBeVisible();
  await expect(page.getByRole("heading", { name: "Get your assistant ready" })).toBeVisible();
  await expect(page.getByRole("link", { name: "Continue setting up" })).toHaveCount(0);
});
