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
| B2 | Past the call allowance | Calls are still answered, and each extra minute costs $0.35. A caller is never cut off or turned away because of a plan. Nothing is charged until step 4.3, which also lets the owner cap extra minutes |
| B3 | Past the chat allowance | Chatting from the dashboard stops until the next period and says when that is |
| B4 | A plan with no call minutes | No number can be connected. If a number is already connected (after a downgrade), callers are asked to leave a message by the phone company's speech recognition, without the live assistant |
| B5 | What is counted | Minutes: the total length of the period's calls, the owner's own included, rounded up once. Chats: questions asked from the dashboard that got a reply. Both are counted from the stored records, so a counter can't drift |
| B6 | Periods | Monthly from the day the plan starts, in UTC. One that starts on the 31st renews on the last day of shorter months |
| B7 | Daily safety limit | Each plan has its own limit on Claude costs per day ($1, $2, $5, $10). A business with no plan keeps the site's setting. The site-wide limit (`LLM_DAILY_SPEND_LIMIT_USD`) still covers everyone together and **must be raised as businesses join** |
| B8 | Businesses with no plan | Everything works as before, within the safety limits. Step 4.3 decides trials and what an unpaid business can do |
| B9 | What a plan may promise | Only what is built. Text messages and inbox reading are in the cost estimates but must not be advertised until they exist |
| B10 | Who the operator is | One account, named in the settings, with its password and a 6-digit code from an authenticator app each time. The admin page opens for 30 minutes, in that browser only. Without both settings the page doesn't exist |

## Steps

| # | Step | Done when |
|---|---|---|
| 4.1 | **Plans and limits.** The four plans as records, usage against each allowance, a page showing both | An allowance can be changed without a deployment; no business can set its own plan |
| 4.2 | **Admin page**, for the site's operator only: subscribers, plans, usage, costs | Every view of a subscriber's data is logged with a reason; an owner who isn't the operator gets nothing |
| 4.3 | **Stripe**, in test mode: checkout, upgrades, downgrades, cancellation, failed cards, extra minutes, usage warnings by email | Each of these works in Stripe's test mode, and a replayed webhook changes nothing |
| 4.4 | **Public home page**: what the product does, the four prices, sign-up | It states nothing unbuilt and no invented reviews or figures |
| 4.5 | **Automations** | Replayed triggers run once; a self-triggering automation stops at its depth limit |
| 4.6 | **Outbound calls** | No call is possible without consent, within-hours and purpose checks |
| 4.7 | **The other 15 industry templates** | Each creates a working business with no made-up prices or answers |
| 4.8 | **Acceptance** | The Phase 4 criteria in [ROADMAP.md](ROADMAP.md) are demonstrated |

## Progress

| Step | State |
|---|---|
| 4.1 | Built (23 December 2026). The four plans are records, so an allowance changes without a deployment. The **Subscription and Billing** page shows the plan, the period's call minutes and chats, and all four plans, and says that choosing and paying aren't built. The operator sets a plan with `python -m app.operator set-plan`, audited with a reason; the app's own database role can't edit plans. Chats stop at the allowance; calls never do. With no call minutes, callers leave a message by speech recognition. Twenty-two deliberate faults were each caught, one only after a test was added for a business with no plan keeping its live calls. **Also fixed, an older fault:** a caller who spoke over the assistant in the moment before its reply began left the conversation marked busy, so their next words got the message-taking script for the rest of the call. Not tried on a real call |
| 4.2 | Built (23 December 2026). **Site administration**, at `/admin`, for the operator only; everyone else gets "Page not found". It lists every business with its plan, usage and Claude's cost, opens one after a reason is typed, sets a business's plan, and changes what a plan costs and includes. It never shows a business's customers, calls, messages or emails, and shows only the last four digits of its numbers. Opening the page, each look at the list, each business opened and each change go in an access log that the app can't edit or delete. Costs are Claude's only: phone, email and hosting aren't recorded. Changing a plan tells nobody and charges nobody. Twenty-one deliberate faults were each caught, two only after a test was tightened. Not yet tried on the live site, which needs the setup below |

## Turning on the admin page

1. In a terminal, in `backend/`: `uv run python -m app.operator admin-key`. It prints a key and stores nothing. Keep it out of chat and email.
2. Add the key to an authenticator app as a time-based code. On a Mac, the Passwords app does this under an entry's "Set Up Code".
3. In the hosting settings of the **app** service, set `PLATFORM_ADMIN_EMAIL` to the operator's sign-in email and `PLATFORM_ADMIN_CODE_KEY` to the key. Both, or the app refuses to start.
4. Sign in and choose **Site administration** at the bottom of the menu.

If the key is lost or seen by someone else, make a new one and replace it in both places.

## What the owner does

1. **Before 4.3:** create a Stripe account and give the app its **test** keys through Railway's settings, never in chat.
2. **Before live payments:** complete Stripe's business verification.
3. **As businesses join:** raise the site-wide daily limit (B7).
