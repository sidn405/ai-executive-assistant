# Terms, privacy, refunds and contact

The pages `/terms`, `/privacy`, `/refunds` and `/contact` are open to everyone. The text is in `backend/app/legal/`, one Markdown file each.
It was written from what the app does, **by software and not by a lawyer**, and every page says it is a draft until the owner of the site has approved it.

## Settings

| Setting | What it is |
|---|---|
| `OPERATOR_NAME` | The person or company that runs the site |
| `OPERATOR_ADDRESS` | Its postal address, on one line |
| `CONTACT_EMAIL` | Where people write for help |
| `TERMS_APPROVED` | The version the owner of the site has approved, such as `2027-01-31`. Leave it out until then |

The first three are public: they are on these pages and at the end of the site's own emails (accounts, invitations, billing, closing a business). They are settings so that they
aren't in this repository. Emails a business sends to its customers don't carry them. Set all three on **app**, and on the worker once it is a service of its own (5.7).
Without them the pages show a blank such as [company name]. With `APP_ENV=production` the app won't start without them, or with a draft.

## Changing the text

1. Change the files. `{company}`, `{address}`, `{email}` and `{product}` come from settings; `{fee}`, `{grace}`, `{kept}` and `{transcript}` from the code.
2. Set `TERMS_VERSION` in `backend/app/config.py` to the day, and `DIGEST` in `backend/app/legal/__init__.py` to what the failing test shows. For a spelling mistake, only `DIGEST`.
3. Everybody is asked to agree again before they go on, and the pages are a draft again until `TERMS_APPROVED` names the new version.

Who agreed to which version, and when, is in `terms_agreements`. It is deleted with the account. The question is asked by the pages, not by the API, and a business's calls
are answered meanwhile.

## Open points for the owner to decide

1. Is the liability limit (12 months of fees), the warranty wording and the promise to cover claims right for this business and its state?
2. State law and courts are named only through the postal address. Should there be arbitration, or a waiver of class actions?
3. Automatic renewal: is what is shown at sign-up, at payment and in the terms enough in every state, and is a reminder needed?
4. Callers' words go to an AI company and are kept as text. The assistant says it is an AI. Must it also say, on every call or in some states, that the call is transcribed?
5. Which payment, tax or agreement records must be kept after an account or a business is erased, and for how long? Today only Stripe keeps payments.
6. Do businesses need a separate data processing agreement? Which state privacy laws apply, and is 45 days to answer right?
7. The terms rule out records protected by health privacy law, because no agreement for them exists. Is that enough?
8. Refunds: if we close a business that did nothing wrong, or stop the service, should the rest of the month be refunded? The rules don't say.
9. If a business refunds its customer, what happens to our 1%? The terms don't say.
10. The promises in the draft that nobody has decided yet: 30 days' notice of a higher price or of the end of the service.
11. Newsletters and outbound calls: consent, records of it, and who is responsible.
