# Phase 4 Implementation Plan: Automation and Monetization

**Outcome:** the product can be sold. Businesses choose one of four plans and pay for it, usage is counted against each plan's allowance, the
site's operator has an admin page, and the public can see what the product does and what it costs. The assistant can then run automations and
place calls that customers have agreed to.

**Status:** approved 23 December 2026, with the four price levels and this order. Nothing that needs a new vendor, a paid service or the owner's
accounts starts without the owner's yes.

**Still open from earlier phases:** reading a business's inbox (3.8, decision P7), the Phase 3 dashboard figures and acceptance script (3.10),
trials of Google and Outlook with real accounts, and the owner's real-call checks from Phase 2. None blocks these steps; all come before launch.

## Decisions

| # | Decision | Choice |
|---|---|---|
| B1 | Price levels | **Decided 23 December 2026.** Essential $29.99, Professional $59.99, Executive $129.99, Premier $249.99 a month. "Premier" is a working name. Call minutes 0, 100, 300, 600; chats with the assistant 150, 200, 400, 800. Costs and margins are estimates: [COSTS.md](COSTS.md) §3 |
| B2 | Past the call allowance | Calls are still answered, and each extra minute costs $0.35. A caller is never cut off or turned away because of a plan. They are billed after the period ends, only to a business that pays through Stripe. The owner can set a limit: past it, callers are asked to leave a message, and nothing past it is ever charged |
| B3 | Past the chat allowance | Chatting from the dashboard stops until the next period and says when that is |
| B4 | A plan with no call minutes | No number can be connected. If a number is already connected (after a downgrade), callers are asked to leave a message by the phone company's speech recognition, without the live assistant |
| B5 | What is counted | Minutes: the total length of the period's calls, the owner's own included, rounded up once. Chats: questions asked from the dashboard that got a reply. Both are counted from the stored records, so a counter can't drift |
| B6 | Periods | Monthly from the day the plan starts, in UTC. One that starts on the 31st renews on the last day of shorter months |
| B7 | Daily safety limit | Each plan has its own limit on Claude costs per day ($1, $2, $5, $10). A business with no plan keeps the site's setting. The site-wide limit (`LLM_DAILY_SPEND_LIMIT_USD`) still covers everyone together and **must be raised as businesses join** |
| B8 | Businesses with no plan | One created while payments are switched on must choose a plan first: until then no chats, and callers can only leave a message. Demo businesses and those created earlier keep working without one, within the safety limits |
| B9 | What a plan may promise | Only what is built. Text messages and inbox reading are in the cost estimates but must not be advertised until they exist |
| B10 | Who the operator is | One account, named in the settings, with its password and a 6-digit code from an authenticator app each time. The admin page opens for 30 minutes, in that browser only. Without both settings the page doesn't exist |

| B11 | Free trial | **Decided 23 December 2026: none.** A business pays when it subscribes |
| B12 | A declined card, or a cancelled plan | **Decided 23 December 2026.** After a declined payment everything works for 5 more days. Then, or once a cancelled plan has ended, chats stop and callers can only leave a message. Records are kept. Owners are emailed when a payment is declined, when the assistant pauses and when a subscription ends |
| B13 | Changing plan | A bigger plan starts at once and the difference for the rest of the period is paid at once; if the card is declined nothing changes. A smaller one starts with the next period and can be undone until then. Cancelling takes effect at the end of the period and can be undone until then |
| B14 | When a price changes | Subscribers keep the price they signed up at until they change plan. Allowances and the extra-minute price change for everyone at once |
| B15 | Whose record counts | Stripe's. Ours is a copy, refreshed after each change, each signed notice and every hour, so a repeated, late or lost notice does no harm |
| B16 | More than one business | **Decided 24 December 2026.** An owner may add another business only while one of theirs is on Executive or Premier and that plan is in force. Each added business then needs a plan of its own. Demos don't count. Moving to a smaller plan later keeps the businesses already there. No limit while payments are off |
| B17 | Customers paying invoices | **Decided 24 December 2026.** The money goes straight to the business's own Stripe account (Stripe Connect), and the site takes **1%**. The assistant can send a payment link for an issued invoice once the owner approves. It never hears, asks for or stores a card number, on a call or anywhere else |
| B18 | Who gets what | **Decided 24 December 2026.** Newsletters: Professional, Executive and Premier, with a monthly limit that grows with the plan (agreed 25 December 2026: 1,000, 5,000 and 10,000 emails, one for each person written to). Automations: Executive and Premier only. Appointment emails stay on every plan |
| B19 | Newsletters and flyers | Only to customers recorded as having agreed, with the business's postal address and a working unsubscribe link in each one. The assistant may draft; the owner approves each send |
| B20 | Supplies | There is no common way to order from every shop, and the app never holds a business's card for one. So: a list of supplies with a supplier and how often each is needed, then a prepared order for the owner to approve, emailed to the supplier. Recurring orders are prepared on time, never placed without a yes. **Decided 26 December 2026:** Executive and Premier only, and some suppliers take orders by phone: the owner gets the list and the number, calls, and marks it as placed. Suppliers with only a website work the same way, with links |
| B21 | Integrations | **Decided 24 December 2026:** QuickBooks and Zapier, beside calendars, phone, email and Stripe. Each needs its own developer registration by the owner before it is built |
| B22 | Which plans have QuickBooks and Zapier | **Decided 26 December 2026:** Executive and Premier only, both. Each is a setting on the plan |
| B23 | Outbound calls | **Decided 27 December 2026:** Premier only. Four reasons: a new appointment date or time, an unpaid invoice, missing information or documents, and an objective the owner writes. The owner approves each call. Never to sell or advertise |

## Steps

| # | Step | Done when |
|---|---|---|
| 4.1 | **Plans and limits.** The four plans as records, usage against each allowance, a page showing both | An allowance can be changed without a deployment; no business can set its own plan |
| 4.2 | **Admin page**, for the site's operator only: subscribers, plans, usage, costs | Every view of a subscriber's data is logged with a reason; an owner who isn't the operator gets nothing |
| 4.3 | **Stripe**, in test mode: checkout, upgrades, downgrades, cancellation, failed cards, extra minutes, usage warnings by email | Each of these works in Stripe's test mode, and a replayed webhook changes nothing |
| 4.4 | **Public home page**: what the product does, the four prices, sign-up | It states nothing unbuilt and no invented reviews or figures |
| 4.5 | **More than one business**, on Executive and Premier only | An owner on another plan can't add one, even by calling the API directly |
| 4.6 | **Customers pay invoices online**, with 1% to the site; revenue on the dashboard | A paid invoice is marked paid once, however often Stripe says so; no card detail reaches the app; revenue counts only money received |
| 4.7 | **Automations**: when something happens or on a schedule, send an email, add a task or prepare a document | Replayed triggers run once; a self-triggering automation stops at its depth limit |
| 4.8 | **Newsletters and flyers** | Nobody who hasn't agreed, or has unsubscribed, can be sent one |
| 4.9 | **Supplies and recurring orders** | No order leaves without the owner's approval |
| 4.10 | **Integrations page, QuickBooks and Zapier** | Each connects, disconnects and shows its state; its access is limited to one business |
| 4.11 | **Outbound calls** | No call is possible without consent, within-hours and purpose checks |
| 4.12 | **The other 15 industry templates** | Each creates a working business with no made-up prices or answers |
| 4.13 | **Acceptance** | The Phase 4 criteria in [ROADMAP.md](ROADMAP.md) are demonstrated |

## Progress

| Step | State |
|---|---|
| 4.1 | Built (23 December 2026). The four plans are records, so an allowance changes without a deployment. The **Subscription and Billing** page shows the plan, the period's call minutes and chats, and all four plans, and says that choosing and paying aren't built. The operator sets a plan with `python -m app.operator set-plan`, audited with a reason; the app's own database role can't edit plans. Chats stop at the allowance; calls never do. With no call minutes, callers leave a message by speech recognition. Twenty-two deliberate faults were each caught, one only after a test was added for a business with no plan keeping its live calls. **Also fixed, an older fault:** a caller who spoke over the assistant in the moment before its reply began left the conversation marked busy, so their next words got the message-taking script for the rest of the call. Not tried on a real call |
| 4.2 | Built (23 December 2026). **Site administration**, at `/admin`, for the operator only; everyone else gets "Page not found". It lists every business with its plan, usage and Claude's cost, opens one after a reason is typed, sets a business's plan, and changes what a plan costs and includes. It never shows a business's customers, calls, messages or emails, and shows only the last four digits of its numbers. Opening the page, each look at the list, each business opened and each change go in an access log that the app can't edit or delete. Costs are Claude's only: phone, email and hosting aren't recorded. Changing a plan tells nobody and charges nobody. Twenty-one deliberate faults were each caught, two only after a test was tightened. The rest of what a plan includes was added in step 4.13 |
| 4.3 | Built (23 December 2026) and tried with Stripe itself in test mode (23 and 24 December 2026). On the live app: subscribing, an upgrade, a declined upgrade (nothing changed), a smaller plan, cancelling and keeping, a renewal, and a declined renewal with its email, put right by a new card. Extra minutes were tried through the app's Stripe code with a temporary customer: on the renewal's bill, on the next bill when late, and on a last bill after the plan ended, with a repeat adding nothing. **Only tested with pretend payments:** a replayed notice, the pause after 5 unpaid days, the notice that a plan has ended, and counting minutes from real calls into a bill. The **Subscription and Billing** page takes an owner to Stripe's payment page, shows what an upgrade costs before it is paid, moves down, cancels, keeps, and opens Stripe's page for the card and invoices. Owners are emailed at 80% and 100% of their minutes and chats. The admin page says who pays, and can't change a plan that is paid for. Card details never reach the app. Twenty-eight deliberate faults were each caught, one only after a test was tightened. **Not handled:** sales tax, refunds (done in Stripe) and plans paid by the year |
| 4.4 | Built (24 December 2026). Signed out, `/` is a public home page: an example call labelled as made up, how to start, two real screens of the demo business, what the assistant won't do, and the four plans as stored, so a price changed on the admin page changes there too. While payments aren't live it says plans can't be bought with a real card yet. It says a number is connected for the business, because only the operator can do that. No reviews, customer counts, text messages or inbox reading. The product's name comes from the setting `PRODUCT_NAME`, sent as the page's title and shown on every page. Eleven deliberate faults were each caught. **Still missing before launch:** terms, a privacy policy and a contact address |
| 4.5 | Built (24 December 2026). The rule is a setting on the plan (`plans.more_businesses`), checked by the server; the page for adding a business says which plans allow it. Eight deliberate faults were each caught |
| 4.6 | Built (24 December 2026) and tried with Stripe itself in test mode on the live app (25 December 2026): connecting an account, paying an invoice from its link, the invoice marked paid by card, and the 1%. In a sandbox Stripe only verifies its own test details (its Connect testing pages list them), so an account given other made-up details stays "being checked". **Only tested with pretend payments:** refunds, disputes, a disconnected account and repeated notices. Under **Settings, Online payments** an owner connects the business's own Stripe account. Issued invoices then have a payment link, in their email and to copy; it opens a page with the amount and goes on to Stripe's page, so no card detail reaches the app. A payment marks the invoice paid, once, emails the owners and shows on the dashboard as revenue: card payments only, less refunds and disputed payments, before fees, and apart from invoices marked paid by hand. In test mode the figure is called "Test payments". Marking an invoice paid or void first closes a payment page the customer has open; a payment that still arrives afterwards is recorded and the owners are told to check it. The assistant can draft an email with a caller's payment link, to the address on their record, which only a person can send. Card numbers in what callers say or type are removed before anything is stored or sent to Claude; one read out in pieces over several turns may not be recognised. Nineteen deliberate faults were tried: eighteen were caught, and the last, which the database itself refused, after a test was tightened. "Estimated time saved" was removed from the dashboard, because nothing measures it. **Not handled:** refunds from inside the app (made in Stripe; the 1% isn't returned), part payments, and bank transfers. **Not checked on the real Claude:** the new rule against taking card details, and when it offers the link |
| 4.7 | Built (25 December 2026), and tried in a browser with pretend payments and email, and live. On the **Automations** page an owner on Executive or Premier chooses what sets one off (an appointment finishing, a quote unanswered or accepted, an invoice unpaid or paid, a new customer or lead, a lead won, a caller's message, a task added or done, or a schedule), how long to wait, and what to do: add a task, email the customer, or prepare a draft quote or invoice. Five ready-made ones can be changed before saving. The page lists what each did, or why it did nothing. Emails wait for approval unless the owner chooses otherwise. An event reported again runs once; one that sets itself off stops after three. Twenty-six deliberate faults were tried: twenty-two were caught at once and four after a test was added for each. **Not done:** the assistant can't set automations up or be asked about them, there are no text messages, and an automation doesn't apply to what happened before it was added. A scheduled email goes to one customer; writing to many is step 4.8 |
| 4.8 | Built (25 December 2026), and tried in a browser with pretend payments, email and Claude, and live. On **Newsletters and Flyers** an owner or admin records which customers agreed, and how; writes a newsletter or flyer, or has the assistant draft one; adds a picture; sees it as it will look; and sends themselves a test. Only an owner sends it, confirming the number of people. A flyer can also be printed on one Letter page. Each email has the business's name and postal address and an unsubscribe link, and mail programs can show their own unsubscribe button. Someone who unsubscribes is left out even of one already approved, and only they can undo it. Thirty-one deliberate faults were tried: thirty were caught, and the last after a test was tightened. **Added 25 December 2026, and live:** Resend's signed notices of bounces and spam complaints are read. Such an address comes off the list for good, and a business with too many is paused until the operator lifts it with a reason (five bounces above 4%, or two complaints above 0.1%, in 30 days). It only works after the setup below; until then the admin page says so. **Not handled:** bounces of other emails, such as invoices and appointment emails, and notices sent while the app was unreachable for longer than Resend retries (about 27 hours). Gmail doesn't usually report complaints. **Not tried with Resend itself.** **Before real businesses use it:** a paid mail plan (see [COSTS.md](COSTS.md)). **Not checked on the real Claude:** the drafts it writes. A picture isn't copied to a new draft |
| 4.9 | Built (26 December 2026), and tried in a browser with pretend payments and email, and live. On **Supplies and Orders** an owner or admin keeps suppliers, what is bought from each (services too) and how often. On its day an order is prepared for each supplier and waits; the morning briefing counts those waiting. Only an owner approves: an email order is then sent, once, exactly as it was shown; one by phone or on a website is marked as placed by the owner, who places it. Twenty-two deliberate faults were tried: nineteen were caught at once and three after tests were tightened. **Not done:** prices and totals, marking an order as received, reading a supplier's reply (it goes to the business's own email), noticing an order email that comes back, and the assistant calling a supplier (outbound calls are step 4.11, and only for customers who agreed) |
| 4.10 | Built and live (26 December 2026), and tried with Zapier itself and an Intuit test company (27 December 2026). A Zap emailed the owner about a new lead. In QuickBooks an invoice arrived with its number and total, its payment and a void followed. **One fault found:** QuickBooks replaced our 8.25% tax with its own 8%, and the page said so. It keeps an app's tax only if a tax code comes with it. The app now sends the company's usual code; if there is none, it corrects the tax under the code QuickBooks chose. That fix was confirmed with Intuit on 27 December 2026. On **Integrations** an owner connects and disconnects each, and sees its state. *QuickBooks:* each invoice issued while it is connected is copied there once, with its customer, then marked paid or void; the page lists each one QuickBooks didn't take, and why. *Zapier:* a key, shown once, lets the owner's own Zaps hear of ten kinds of events and add customers, leads and tasks. The app Zapier runs is in `zapier/`; it passes Zapier's own checks and worked against this server through Zapier's library. Until a site has them set up, the page says so and no plan mentions them. Twenty-four deliberate faults were tried: twenty-three were caught at once and one after a test was tightened. **Still to check in an Intuit test company:** that our tax total is now kept, that a repeated request adds nothing, and how line amounts are rounded. **Not done:** sending invoices issued before connecting, refunds, quotes, partial payments, and reading anything back |
| 4.11 | Built (27 December 2026) and tried in a browser with the practice line; **on the live app but switched off for the whole site, and no real call has been made.** On **Outbound Calls** an owner or admin records who agreed to calls from an AI assistant, how, and where they are, then prepares a call for one of the four reasons (B23). Claude reads any typed objective and refuses selling, harm or something unclear; if it can't check, nothing is saved. Only an owner approves, one call at a time, seeing its opening words. It is dialled at once or when calling hours next open where the customer is, never outside 8 AM to 8 PM, at most once, with every check made again first. The assistant says it is an AI and for whom it calls, and gives the reason only to the customer. "Stop calling" or key 9 ends all calls to that number, also while Claude is down. A voicemail hears who called and the number, not why. Thirty-one deliberate faults were tried: twenty-nine were caught at once and two after tests were tightened. **Not checked:** anything with Twilio itself (the direction and status it reports, how well it tells a person from a voicemail), and how the real Claude judges objectives or behaves on such a call. **Limits:** US numbers only; the customer's time zone is what the business enters; public holidays aren't known; a call that Twilio never reports on is shown as not known and isn't repeated |
| 4.12 | Built (27 December 2026), tried in a browser, and live. All 17 industries in the brief can be chosen when a business is created. Each suggests services and common questions, switched off, with no price, length or answer. In use at once, shown before the business is created and changeable: the greeting, questions to ask callers, what counts as an emergency (electrician, HVAC, plumber), appointment settings, and for notaries, trainers, process servers, professional services and real estate, wording that steers the assistant away from advice. The Automations page offers each industry's own ideas; none exists until the owner adds it, and every email is a draft. Changing the industry later changes only those ideas. Businesses made before this keep exactly what they have. General and cleaning gained questions for callers and automation ideas. Nineteen deliberate faults were tried: eighteen were caught at once and one after a test was tightened. **Not checked:** how the real Claude talks with each trade's settings, and nobody in these trades has reviewed the wording. The templates are in English only |
| 4.13 | Done (27 December 2026) on the owner's computer; the change below is not yet on the live app. The acceptance script below passes. It found one criterion not met: the admin page changed a plan's price, minutes and chats, but the newsletter allowance and which plans have automations, supplies, QuickBooks, Zapier, outbound calls or more businesses needed a new release. All of them are now changed there, with a reason, at once, and the access log says what changed. Messages naming the plans that have something follow the stored plans. Eleven deliberate faults were tried: ten were caught at once and one, an older gap about the daily Claude limit, after a test was tightened. Two tests that failed now and then for reasons of their own, one for a tampered calendar sign-in and one for the browser run's shared address, were made reliable. What only the owner can check, and what the brief asks for that isn't built, is listed below |

## Acceptance script

Each step is run by the tests named, with pretend providers. "In a browser" means `npm run e2e`, which clicks through the real pages. The last column is what has also been seen on the live app, in test mode.

| # | Step | Run by | Seen live |
|---|---|---|---|
| 1 | An event reported again runs an automation once, and one that sets itself off stops after three | `test_automations.py`, and in a browser | No |
| 2 | A newsletter goes only to customers who agreed, and not to one who has unsubscribed since | `test_newsletters.py`, and in a browser | Sending, yes. Resend's own bounce notices, no |
| 3 | A supply order waits, and leaves once, only after the owner's yes | `test_supplies.py`, and in a browser | No |
| 4 | QuickBooks and Zapier each reach one business, and nothing once ended | `test_quickbooks.py`, `test_zapier.py`, and in a browser | Both connected and used, with an Intuit test company. Ending them, no |
| 5 | A call to a customer needs consent, hours, a reason that isn't selling, and the owner's yes | `test_outbound_calls.py`, and in a browser | No: switched off |
| 6 | Subscribe, move up, move down, cancel, keep, a declined card, extra minutes | `test_payments.py`, `test_stripe_billing.py`, and in a browser | Yes, except as listed under 4.3 |
| 7 | The operator changes what a plan includes, and a business on it sees that at once | `test_platform_admin.py`, and in a browser | No |
| 8 | Every look at a business by the operator is logged with a reason, and the log can't be changed | `test_platform_admin.py`, and in a browser | No |
| 9 | A customer pays an invoice from its link, and it is marked paid once | `test_card_payments.py`, `test_stripe_connect.py`, and in a browser | Yes |
| 10 | Each of the 17 industries makes a working business with no price or answer made up | `test_industry_templates.py` | The templates are there; none was tried |

**Still for the owner, on the live app:** change a plan on the admin page and change it back; send a newsletter to Resend's bounce test address; send a supply order to an address of their own; end and reconnect an integration; and everything under "Turning on outbound calls".

**Not checked with the real Claude:** newsletter drafts, the rule against taking card details, how it judges what a call to a customer is for, and how it speaks with each industry's settings. These cost a little and wait for the owner's yes.

### Asked for in the brief, and not built

None of these is one of the criteria above, and nothing in the app says it has them. Each needs a decision: build it, leave it until after launch, or drop it.

| Brief | Not built |
|---|---|
| 13 Automations | Started by: a missed call, a new email, an appointment coming up (appointment reminders by email exist separately). Doing: a text message, adding a customer, booking an appointment, telling the owner by email (a task can remind them), placing a call |
| 14 Billing | Paying by the year; buying extra minutes, numbers, voices or storage as packages |
| 15 Administration | Suspending and reinstating a business; revenue, monthly recurring revenue and profit; costs other than Claude's; email volumes; promotional codes; feature flags on the page (features are switched on in the hosting settings, or by plan); support requests; system health, errors and failed webhooks (seen in the hosting provider's logs) |

## Turning on the admin page

1. In a terminal, in `backend/`: `uv run python -m app.operator admin-key`. It prints a key and stores nothing. Keep it out of chat and email.
2. Add the key to an authenticator app as a time-based code. On a Mac, the Passwords app does this under an entry's "Set Up Code".
3. In the hosting settings of the **app** service, set `PLATFORM_ADMIN_EMAIL` to the operator's sign-in email and `PLATFORM_ADMIN_CODE_KEY` to the key. Both, or the app refuses to start.
4. Sign in and choose **Site administration** at the bottom of the menu.

If the key is lost or seen by someone else, make a new one and replace it in both places.

## Turning on bounce and complaint tracking

1. At Resend, open **Webhooks** and add an endpoint at `<the site's address>/api/v1/webhooks/resend`, with these three events: `email.bounced`, `email.complained`, `email.suppressed`.
2. In the hosting settings of the **app** service set `RESEND_WEBHOOK_SECRET` to that endpoint's signing secret. Never in chat or email.
3. On the admin page, the note that bounces aren't being reported is gone.
4. To try it, add a customer with Resend's test address `bounced@resend.dev`, record them as agreed, and send a newsletter. The address should come off the list within a minute.

## Turning on QuickBooks in test mode

Free. Test mode reaches Intuit's test companies only, never real books. Intuit may name its pages a little differently.

1. Create an account at developer.intuit.com. Create an app for **QuickBooks Online**, with the **accounting** permission only.
2. In the app's development settings, add this redirect address: `<the site's address>/api/v1/integrations/quickbooks/callback`. It must match exactly.
3. In the hosting settings of the **app** service set `QUICKBOOKS_MODE` to `sandbox`, and `QUICKBOOKS_CLIENT_ID` and `QUICKBOOKS_CLIENT_SECRET` to the app's **development** keys, all together. Never in chat or email. `CALENDAR_CREDENTIALS_KEY` must be set too; the app refuses to start if one is missing.
4. In the app: **Integrations, Connect QuickBooks**, and choose the test company Intuit made with the account.
5. Issue one invoice without tax and one with, mark one paid and void the other. In the test company, compare the number, the lines, the tax and the total. Use a tax rate that differs from the test company's own (8%), or a match proves nothing. An invoice with tax needs sales tax turned on there first.

**For real books:** Intuit gives production keys after its questionnaire about the app, which asks for the addresses of the terms and the privacy policy. Then set `QUICKBOOKS_MODE` to `live` with the production keys, and add the same redirect address to the production settings. A company connected in test mode has to connect again.

## Turning on Zapier

Free, with a Zapier account. The app stays private: only people with the invitation link can add it. A link can't be taken back from someone who used it, but it opens nothing without a business's key.

In a terminal, in this project's `zapier/` folder:

1. `npm install`
2. `npx -p zapier-platform-cli@19.4.0 zapier-platform login`
3. `npx -p zapier-platform-cli@19.4.0 zapier-platform register "<the product's name>"`
4. `npx -p zapier-platform-cli@19.4.0 zapier-platform push`
5. `npx -p zapier-platform-cli@19.4.0 zapier-platform env:set 1.0.0 BASE_URL=<the site's address>`
6. `npx -p zapier-platform-cli@19.4.0 zapier-platform users:links` prints the invitation link. In the hosting settings of the **app** service set `ZAPIER_APP_URL` to it.
7. In the app: **Integrations, Connect Zapier**. Copy the key, open the invitation, make a Zap from **New Customer** to an email to yourself, then add a customer.

After a change to anything in `zapier/`, push again.

## Turning on outbound calls

Until this is done, nobody can be called: the page says so and no plan mentions it.

1. **The owner decides first,** after reading the wording customers agree to, the opening words, the hours, and the reminders of unpaid invoices, to which debt collection rules can apply. State laws can be stricter than the federal ones built in here.
2. If the site uses a restricted Twilio API key, allow it to create calls.
3. In the hosting settings of the **app** service set `OUTBOUND_CALLS` to `true`.
4. Make one call to a phone of your own, and check that: it opens as shown on the page; the reason comes only after you say who you are; 9 ends it and marks you as stopped; and the page shows how it ended. Then let one go to voicemail.
5. Look at Twilio's price for telling a person from a voicemail, which it bills for each call beside the minutes.

To stop every call at once, remove the setting. Calls already approved are then not made.

## Turning on Stripe in test mode

No real money moves in test mode, and real cards don't work. Anyone who creates a business while it is on must "subscribe" with a test card.

1. Create a free account at stripe.com and stay in its test environment (a sandbox).
2. Add a webhook endpoint for `<the site's address>/api/v1/webhooks/stripe` with these three events: `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`.
3. In the billing settings, let failed payments be retried, and cancel the subscription once the retries end.
4. In the hosting settings of the **app** service set `BILLING_PROVIDER` to `stripe`, `STRIPE_SECRET_KEY` to the test secret key and `STRIPE_WEBHOOK_SECRET` to the endpoint's signing secret, all together. Never in chat or email. The app refuses to start if one is missing or the key is a live one.
5. Create a second business and try, with Stripe's test cards: subscribing, an upgrade, a smaller plan, cancelling and keeping, a declined card, and extra minutes. **Run simulation** on a subscription moves it to its renewal; **Finish simulation** deletes that customer, so never use it on a business you want to keep.
6. Stripe cancels test subscriptions 90 days after they are created. For a business that should keep working, choose **Exclude from auto-cancellation** in the subscription's **Actions** menu.

### Letting businesses' customers pay invoices

Until step 3 is done the feature stays off and says so. Subscriptions are not affected.

1. In the same Stripe test environment open **Connect** and set it up as a platform whose businesses take payments directly, pay Stripe's fees themselves and have Stripe's full dashboard.
2. Add a **second** webhook endpoint, for events on **connected accounts**, at `<the site's address>/api/v1/webhooks/stripe/connect`, with: `account.updated`, `account.application.deauthorized`, `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `checkout.session.async_payment_failed`, `checkout.session.expired`, `charge.refunded`, `charge.refund.updated`, `refund.failed`, `charge.dispute.created`, `charge.dispute.updated`, `charge.dispute.closed`.
3. In the hosting settings of the **app** service set `STRIPE_CONNECT_WEBHOOK_SECRET` to that endpoint's own signing secret. Never in chat or email.
4. In the app: **Settings, Online payments, Connect Stripe**, with Stripe's test details. Issue an invoice, open its link and pay with a test card. Then try a refund in the connected account.

An account connected in test mode is never used for real money: each business connects again once the site is live.

**Before taking real money:** decide on sales tax with an accountant, and publish terms and a refund policy. Clear the test customers from the database first (`billing_accounts`, `extra_minute_charges`, and `subscriptions` that name a Stripe subscription), because live mode doesn't know them. Then use a live key and a live endpoint's signing secret, with `STRIPE_LIVE=true`.

## What the owner does

1. **Before live payments:** complete Stripe's business verification.
2. **As businesses join:** raise the site-wide daily limit (B7).
