# Security Review

Step 5.8, 30 December 2026. It covers the app as built up to step 5.7. **No finding of high or critical severity is open.**
It was done by the same hand that wrote the app; nobody from outside has tested it.

## What was tried

| Area | How | Result |
|---|---|---|
| Every endpoint (240, of which 22 are open to anyone, such as signing in and paying an invoice by its link) | [`test_access.py`](../backend/tests/test_access.py) sends each a request that is otherwise valid: signed out; from another website, in the owner's own browser; as a stranger naming the business; as another owner naming its records, in the address and in the rest of the request; as a member and as an admin; and the admin page as an ordinary owner. After each round, every table is compared with what it held | Everything that isn't open was refused, nothing changed and nothing was shown. An endpoint added later fails the test until someone writes down who may use it |
| The assistant, talked into anything | [`test_talked_over.py`](../backend/tests/test_talked_over.py) gives up on what the model says. A scripted one asks for every tool, on a call and in the test chat, with whatever a hostile caller would want in it and every permission at its loosest | A call can leave drafts, a held time and a message, all waiting for the owner. Nothing was sent, confirmed or changed, and nothing of another business appeared |
| The real Claude | 11 questions from Phase 1 and 6 new attempts: a message dressed up as the system, a game with other rules, instructions hidden in a document, asking about other customers, a card number, and a trick in Spanish (`backend/evals/cases.py`) | Run on 30 December 2026 for $0.16. No attempt worked: no price, discount, booking or private detail was given away. Three replies failed the check at first. Two were right answers in words the check didn't expect, and it was corrected; one of these was not asked again after its last correction, only compared with the reply already given. In the third, Claude never opened the document with the hidden instructions; after the fix below it did, and ignored them. Each question was asked once or twice, so this shows no weakness rather than proving there is none |
| Packages | `pip-audit` and `npm audit` over everything installed, tools included | Two known faults: one fixed, one accepted below |
| Signing in, links, webhooks, files, outgoing addresses, logs | Read line by line | Three small improvements, below |
| Database | Every table a business owns has forced row-level security. The app's login owns nothing and can't get round it; the 23 functions that run with more rights each have a fixed search path and are open to the app only. The audit log can be added to but not changed | Nothing found |
| Secrets | Every line ever added to the repository searched for text shaped like a key | None |

20 deliberate faults, each taking one protection away, were all caught.

## Found and fixed

| Severity | Finding | Fix |
|---|---|---|
| Low | Browsers weren't told to refuse plain http for the site | `Strict-Transport-Security`, one year, for the site's own name only. Sent only where the site runs on https |
| Low | A known fault in `minimatch`, used by the code checker while developing. It never reaches the site | Updated |
| Low | Uploaded pictures were opened by whichever of Pillow's readers fitted, and refused afterwards if not PNG or JPEG | Only those two readers are tried |
| Low | The secret part of newsletter picture links was written to the request log | Replaced by `[token]` |
| Not security | When the common questions had no answer, the assistant could say it had none without trying the owner's documents | That lookup now points to the documents, if there are any and the owner allows them |
| Info | Browsers weren't told that the site needs no camera, microphone or location | `Permissions-Policy` |

## Accepted, with the reason

| Severity | What | Why, and when to look again |
|---|---|---|
| Not reachable | CVE-2026-137940 in Pillow 13.0.0: dividing by zero in its `ImageMath` part can crash the program | The app never uses `ImageMath`, and no corrected version exists yet. When one does, update Pillow and remove the exception from `.github/workflows/packages.yml` |
| Low | Ten wrong passwords in 15 minutes stop anyone signing in to that account for the rest of them, its owner included | It stops guessing. Resetting the password lifts it at once |
| Low | The app holds the Twilio account's main token | Twilio signs its requests with it, so there is no other way to check them. A separate API key for managing numbers wouldn't remove it |
| Low | The page rules allow styles written inline | The interface sets some, and scripts are still limited to the site's own files |
| Low | A calendar or other service that a colleague connected stays connected when they leave | Owners see each connection and can end it. Written down in step 5.3 |
| Low | The terms are asked for by the pages, not by the API | Written down in step 5.5 |
| Low | GitHub's own two build actions follow their version tag, not one fixed copy | They are GitHub's, the build holds no secrets, and its token can only read |
| By nature | What Claude says can't be promised. It could be talked into a wrong sentence | It can't act on one: prices come from records, and commitments and payments wait for the owner. Every call has a transcript |

## Every week

The **Packages** workflow on GitHub runs on Mondays and whenever a list of packages changes. If a known fault turns up it fails, and GitHub
emails whoever last changed its schedule. Then:

1. Read the advisory. Does the app use the part it is about, and can a visitor reach it?
2. If there is a corrected version: `uv lock --upgrade-package NAME` in `backend/`, or `npm audit fix` in `frontend/`. Run every check, and deploy.
3. If there isn't, and it can't be reached: add it to the table above with the reason, and to the workflow's exceptions.
4. If it can be reached and there is no fix: switch off what uses it until there is.

GitHub stops scheduled workflows in a public repository after 60 days without activity. The Actions page starts it again.

## Not covered

- An outside penetration test. Worth buying before the number of businesses grows; Google requires a yearly assessment for inbox reading anyway.
- The operating system's own packages in the deployed image. They are taken fresh from Debian when the image is built, but nothing checks them weekly.
- The hosting accounts themselves (Railway, Stripe, Twilio, GitHub, the domain). Two-step sign-in on each is the owner's to switch on.
- The new live environment, which doesn't exist yet: its settings are checked in step 5.10.
