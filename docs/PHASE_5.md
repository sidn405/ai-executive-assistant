# Phase 5 Implementation Plan: Launch

**Outcome:** strangers can sign up, pay with real cards and rely on it. Lost data can be brought back, faults are noticed before customers report
them, and a business owner can set everything up without help.

**Status:** approved 27 December 2026, with the recommended decisions below. Nothing that costs money, needs a new vendor or touches live accounts starts without the owner's yes.

**Not in Phase 5:** reading a business's inbox, text messages, yearly billing and add-on packages, promotional codes, more automation triggers and actions.
None may be advertised. See L8.

## What was found while planning

| Area | Now |
|---|---|
| Live copy | One, running as `staging` with test payments. The product's address already points at it, and its database holds test customers |
| Backups | Railway offers daily, weekly and monthly copies of the database, kept 6, 27 and 89 days ([documentation](https://docs.railway.com/volumes/backups)). They have been on here since 29 December 2026. Wiping the volume deletes them all, so a second copy elsewhere is needed |
| Faults | Written to the hosting logs only. Nobody is told. On 23 and 24 December the health check failed briefly 11 times (since looked into: [ALERTS.md](ALERTS.md)) |
| Accounts | No optional second sign-in step for subscribers, no change of password while signed in, no inviting colleagues |
| Leaving | A business can't download its data, and neither a business nor an account can be deleted |
| Legal pages | None: no terms, privacy policy or contact address on the site |
| Phone numbers | Connected by hand from a command line by the operator, one business at a time |
| Capacity | One copy of the app also does the background work. Never tested under load |

## Decisions

| # | Decision | Choice |
|---|---|---|
| L1 | How to go live | **A new, empty live copy beside the present one.** The product's address moves to the new one, and the present one stays as the test copy at its Railway address. Real and test customers never share a database, and changes can be tried first. Costs about another $30 a month (an estimate, [COSTS.md](COSTS.md) §3) |
| L2 | Second copy of backups | A nightly encrypted copy with a different company from the host. **Decided 27 December 2026: Cloudflare R2**, free for the first 10 GB (the database is 15 MB). Encrypted with `age` to a key only the owner has |
| L3 | Being told about faults | **Sentry's free plan**: one user, 5,000 errors a month, email alerts, one uptime check ([prices](https://sentry.io/pricing/), read 27 December 2026). Message contents, transcripts, names, phone numbers and tokens are removed before anything is sent. The other way is emails from the app itself, which can't report that the app is down |
| L4 | Phone numbers for new businesses | The owner of a paid plan with minutes picks a number during setup and the app buys it (about $1.15 a month each). One a business, only after a payment has succeeded, with a site-wide limit the operator sets. Until 5.6, the operator still connects each one by hand |
| L5 | Deleting a business | The owner confirms with their password. It stops working at once, can be undone for 30 days, then everything is erased. Copies in backups go as the backups expire. An accountant says what payment records must be kept |
| L6 | Concurrent calls to test | **20 at once**, within the response target from Phase 2 (half under 1.5 s, 95% under 2.5 s). Pretend callers and a pretend Claude at realistic speed cost nothing; a smaller run on the real Claude is asked about first |
| L7 | First customers | **Five businesses by invitation**, for two weeks, before anyone can sign up |
| L8 | From the brief, not built | **In Phase 5:** suspending and reinstating a business, errors and failed notices on the admin page. **After launch:** inbox reading, texts, revenue and profit figures, the rest. Inbox reading waits because Google requires a security assessment every year |

## Steps

The order puts protecting data first, then what customers see, then the tests that need everything in place.

| # | Step | Done when |
|---|---|---|
| 5.1 | **Backups.** Railway's schedules on, a nightly encrypted copy elsewhere, and written instructions for bringing one back | A backup is restored into a separate database, checked against the original, and the time it took is recorded |
| 5.2 | **Knowing when something breaks.** Error reports and an outside uptime check; alerts for failed background jobs, failed provider notices and the daily Claude limit running low; the health-check failures explained | A deliberate fault, a stopped app and a stuck job each reach the operator by email, and the report holds no customer details |
| 5.3 | **Accounts.** Optional second sign-in step with recovery codes, change of password and email, breached-password check, inviting and removing colleagues with their roles | Each works in a browser. Someone removed loses access at once, on every device |
| 5.4 | **Leaving, and suspending.** Download everything a business has; delete a business or an account (L5); the operator suspends and reinstates with a reason | After erasing, a search of every table finds nothing of that business, and another business's records are untouched |
| 5.5 | **Terms and trust pages.** Terms, privacy policy, contact and refund pages, agreement recorded at sign-up with the version. Marked as a draft until the owner approves the text | The pages are linked from the home page and sign-up. Drafts are refused on the live copy |
| 5.6 | **Guided setup.** The brief's 16 steps on one page with progress: voice preview, services, knowledge, phone number (L4), calendar, permissions, plan, test call. Optional ones can wait. Email setup covers sending only | Someone who isn't technical finishes it without help, watched but not guided |
| 5.7 | **Room to grow.** Background work in its own service, the visitor's real address used everywhere, finished job records cleaned up, load tests | 20 calls at once for 30 minutes meet the target (L6), and the slowest pages stay under one second |
| 5.8 | **Security review.** Every endpoint tried as another business, signed out and as a lower role; attempts to talk the assistant into breaking its rules, some on the real Claude; packages checked for known faults, then weekly | No open finding of high or critical severity. What is accepted is written down with a reason |
| 5.9 | **Open checks from earlier phases.** The list below | Each is ticked, or moved with the owner's agreement |
| 5.10 | **The live copy.** New environment (L1), live keys, address moved, a rehearsed way back | One real subscription and one real invoice payment go through and are refunded. No pretend provider is running |
| 5.11 | **First customers.** Five invited businesses (L7), a daily look at faults and costs, real costs put in [COSTS.md](COSTS.md), then open sign-up. A recorded walkthrough with made-up customers | Two weeks with no lost call, no message to the wrong business and no unexplained fault |

Each step is its own pull request or two, tested the way earlier steps were, and is on the test copy before the next one starts.

## Progress

| Step | State |
|---|---|
| 5.1 | The nightly encrypted copy is on, and one from the live site was restored on 28 December 2026: 71 tables and 1,084 rows, all the same, in 1 s. `backend/backups/` makes an encrypted copy, sends it to R2, and restores one into a new database, comparing every table with what it held. It reads through its own login, which can change nothing. The tests make and restore a real one; 13 deliberate faults were each caught. The nightly schedule started its first run by itself on 29 December 2026, and Railway's own daily, weekly and monthly schedules are on. [BACKUPS.md](BACKUPS.md) has the steps for turning it on |
| 5.2 | **On, and tried on the live site** on 28 and 29 December 2026: a test fault, the site being down (twice) and a missed backup each reached the operator by email. A stuck job made the outside address fail, and was done once jobs were back on; its email didn't come, most likely because the alert lacked a trigger; a repeat outage has since been emailed. The app reports faults with nothing about a customer, an outside address fails when the site or its background jobs stop, and the nightly backup says how it went. The December failures: the whole app froze, using almost no processor, most likely paused by the host; not proven, and not seen since. It now records what a freeze was. 18 deliberate faults were each caught. [ALERTS.md](ALERTS.md) |
| 5.3 | Built 29 December 2026, and tried in a browser on a test copy. **Settings, Account:** change of email and password, and two-step sign-in with ten recovery codes. **Settings, Team:** an owner invites an admin or a member, changes roles and removes people; someone removed was refused at once on two devices. **Decided the same day:** colleagues come with Professional and up, changeable on the admin page, and new passwords are checked against known breaches. If a business moves down to Essential, its colleagues can't open it until it moves up again; its owners can. 27 deliberate faults were each caught. The owner removed a test colleague on the live site the same day, and that person could no longer open the business; the page they land on now says so. **To do once it is live:** set `BREACHED_PASSWORD_CHECK` to `true` on **app**. Known limit: calendars and other services a colleague connected stay connected when they leave |
| 5.4 | Built 29 December 2026, tried in a browser on a test copy, and live the same day. The owner suspended and reinstated a business there, and the emails arrived. **Settings, Account:** download everything, delete the business, delete the account. **Site administration:** suspend and reinstate, with a reason. A closed business shows one page that says why, with what its owner may still do. A test puts a row in every table a business can have, erases it, finds nothing left in any, and another business the same as before. 32 deliberate faults were each caught, one only after its test was made stricter. **Waiting for the accountant:** which payment records must be kept after erasing; today only Stripe keeps them. **Known limits:** the phone number of an erased business must be released by hand until 5.6 |
| 5.5 | Built 29 December 2026, and tried in a browser on a test copy. Terms, privacy, refund and contact pages, linked from the home page, sign-up, sign-in, the menu and billing, and marked as drafts. Signing up needs a tick, recorded with the version; people who agreed to another version are asked again. Production refuses to start with a draft. The site's own emails end with who runs it. **Decided:** a plan can be cancelled at any time and works to the end of the paid month; no refund for part of a month, except for a mistake or where the law requires one. 16 deliberate faults were tried: 15 were caught at once and one after a test was added. **To do:** set the three settings on **app**, and have the owner approve the text and decide the open points in [TERMS.md](TERMS.md). **Known limit:** the API doesn't ask for the agreement, only the pages do |
| 5.6 | Built 29 December 2026, and tried in a browser from sign-up to finish with pretend payments and numbers. One page with the 16 steps and a progress bar, which a new business opens on; the dashboard and a bar on other pages lead back to it. An owner with a paid plan picks a number and the app buys it; erasing the business gives it back. 27 deliberate faults were tried: 21 were caught at once, and the other 6 after tests were added, which also turned up and fixed a fault where the same job run twice at once gave back a working number. The two voice samples were recorded from a real call on 30 December 2026. **Not tried yet:** buying and giving back a real number. **To do:** set `PHONE_NUMBER_LIMIT` and `TWILIO_FALLBACK_URL`; watch someone who isn't technical finish it. **Known limits:** US local numbers only; a number goes on costing after a plan ends until it is released; while Stripe is in test mode, a test payment buys a real number |
| 5.7 | Built 30 December 2026. 20 pretend calls at once for 30 minutes (902 calls, 5,412 replies) met every target: half of the replies within 1.3 s and 95% within 1.8 s, with a pretend Claude at an assumed speed; the site itself adds 0.1 s or less to 95% of them. The slowest page took 0.4 s. Background jobs run side by side, and can run in a service of their own: before, 20 calls held up a password email for over a minute; now it leaves within about a second. The test also found that a business with 5,000 customers could wait two seconds for its customer list, and that is fixed. Visitors' real addresses were already used; production now refuses to start without that setting. Finished job records are erased after 90 days. 19 deliberate faults were tried: 15 were caught at once and 3 after tests were made stricter; the last changes nothing anyone could notice. Figures and what the test leaves out: [LOAD_TEST.md](LOAD_TEST.md). **To do:** add the `worker` service on Railway, which adds to its bill ([DEPLOYMENT.md](DEPLOYMENT.md)); run the test in the new environment (5.10). **Not tested:** the real Claude under load |
| 5.8 | Built 30 December 2026. All 240 endpoints were tried signed out, from another website, as another business and as each lower role; an assistant that had been talked into anything was given every tool; packages, sign-in, webhooks, files, the database's rights and the repository's history were checked. Nothing of high or critical severity was found. Five small things were fixed and the rest is accepted with reasons: [SECURITY_REVIEW.md](SECURITY_REVIEW.md). Known faults in packages are looked for every Monday. 20 deliberate faults were each caught. Six new attempts to trick the real Claude, and the 11 earlier questions, cost $0.16; none worked. They also showed that it could overlook an uploaded document, which is fixed |

## Open from earlier phases (step 5.9)

- [ ] Phase 2: response times over 50 measured turns, interrupting, transfers, and leaving a message with Claude switched off, on real calls
- [ ] Phase 3: Google calendar with a real account (Apple is done; **decided 30 December 2026: Outlook isn't offered**, so the page doesn't mention it unless Microsoft's settings are filled in); dashboard figures and the acceptance script (3.10)
- [x] Phase 4: changing a plan on the live admin page (done 30 December 2026: a new chat allowance showed at once on the home page and on Billing); a bounced newsletter (done 30 December 2026: the newsletter said it came back, and the address came off the list by itself); a real supply order by email (done 30 December 2026: it arrived once approved, and showed as ordered. The quantity's arrows moved by 0.01, here and on quotes, invoices and automations; they now move by 1); ending and reconnecting an integration (done 30 December 2026 with QuickBooks in test mode: an invoice issued while it was disconnected wasn't sent, one issued after was sent once, and nothing was copied twice)
- [ ] Outbound calls: the owner's decision first, then a test call and a voicemail to the owner's own phone. Launch doesn't wait for this: they stay off
- [x] Refunds and disputed payments. **Tried with Stripe itself in test mode on 30 December 2026:** part of an invoice's payment refunded, and separate test payments with a dispute (answered, then lost), a bank's question and a refund that should fail later. Stripe's notice reached the app, and the site's 1% stays with the site after a refund. The owner wasn't told about disputes or failed refunds, and a lost dispute still asked for an answer; both are built. The same day the owner paid an invoice on the live app with the dispute test card: both emails arrived and the invoice shows the dispute. The owner has added `charge.refund.updated` and `refund.failed` to the live Stripe endpoint
- [x] The real Claude: newsletter drafts, card details spoken by a caller, outbound call reasons, industry questions, the emergency caller again. The 49 questions (`backend/evals/`) were asked on 30 December 2026, $0.44 in all. All 17 industry answers, 4 card or bank details and 7 emergency callers were right. Drafts kept to the records, but wrote prices as "120.00 USD". **Found by the run, and fixed:** checking the reason typed for an outbound call failed every time, so no such call could be prepared. Asked again after the fixes, the 16 reasons and 5 drafts were all right. **Found while writing them, and fixed:** a card number followed at once by its expiry date, or said as words, was not hidden before it was stored. **Known limit:** a number given in pieces, or read as "forty-two forty-two", is still not hidden

## What only the owner can do

The accountant, Stripe, Google and Intuit can take weeks.

| What | Needed by |
|---|---|
| Read and approve the terms, privacy policy and refund rules, and decide the open points in [TERMS.md](TERMS.md) | 5.10 |
| An accountant: whether and where the subscriptions need sales tax | 5.10 |
| Stripe: business verification, for live payments and for paying out to businesses (Connect) | 5.10 |
| Google: approval of the calendar sign-in for outside customers. Intuit: production keys, with the app renamed and given a logo. Zapier: publishing can follow launch | 5.10 |
| Twilio: check the account is upgraded, and ask what limits apply to calls at once and numbers owned | 5.6 |
| A contact address and a postal address for the site's own emails and pages | 5.5 |
| Cloudflare R2 and the backup key ([BACKUPS.md](BACKUPS.md)); a Sentry account | 5.1 and 5.2 |
| Someone who isn't technical, for the setup test; five businesses for the first two weeks | 5.6 and 5.11 |

## Costs to expect

| Item | A month |
|---|---|
| Second copy of the site (L1) | About $30, estimated |
| Resend, before businesses send newsletters | $20 for 50,000 emails |
| Error reports | $0 on the free plan |
| Second backup place | $0 for the first 10 GB, then $0.0185 for each GB ([prices](https://developers.cloudflare.com/r2/pricing/), read 27 December 2026) |
| Phone numbers | $1.15 for each business that has one |
| Claude | Grows with use. The site-wide limit of $5 a day must be raised before launch, and the limit in the Claude Console with it |

Accountant fees are not included.

## Acceptance

The five Phase 5 criteria in [ROADMAP.md](ROADMAP.md), which steps 5.1, 5.8, 5.7, 5.6 and 5.5 demonstrate, in that order. Opening sign-up to
everyone also needs 5.10 and 5.11.
