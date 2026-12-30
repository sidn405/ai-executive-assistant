# Providers, Credentials and Estimated Costs

Prices checked 12 December 2026. **Margins below are estimates from assumed usage, not measurements.**
Actual cost is recorded in `usage_events` from Phase 1, and should replace these figures before pricing is final.

## 1. What you need, and when

| Phase | Service | Credential | Lead time and notes |
|---|---|---|---|
| 1 | Anthropic | API key | Optional at first: a labelled mock runs without it |
| 1 | Resend | API key and verified domain | Optional locally. Needs a domain and DNS access |
| 2 | Twilio | Account SID, auth token, number | Accept the AI/ML Features Addendum to use ConversationRelay |
| 2 | Twilio A2P 10DLC | Brand and campaign registration | **Start early.** Needed for US texting from local numbers |
| 3 | Google Cloud | OAuth client | **Start early.** Gmail needs verification and a security assessment, see §4 |
| 3 | Microsoft Entra | App registration | Publisher verification for outside customers |
| 3 | Voyage AI | API key | **Decided 15 December 2026.** Add a payment method (for normal rate limits and to opt out of training), opt out under Organization, Terms of Service |
| 4 | Stripe | Test keys, then live keys | Live mode needs business verification |
| 5 | Railway | Account | Paid plan |
| 5 | Error monitoring | Project key | Vendor to be decided |

## 2. Unit prices

| Item | Price |
|---|---|
| Claude Opus 5.5 | $4 input, $20 output per million tokens; cache reads $0.20 |
| Twilio ConversationRelay | $0.07 per minute |
| Twilio local voice | $0.0085 per minute inbound, $0.014 outbound |
| Twilio number | $1.15 per month |
| Twilio recording | $0.0025 per minute, plus $0.0005 per minute per month stored |
| Twilio SMS | $0.0083 per segment, plus about $0.0035 to $0.005 carrier fee |
| 10DLC, sole proprietor | About $4 to $4.50 brand and $15 vetting once, then $2 per month |
| Resend | Free to 3,000 emails per month (100 per day), then $20 for 50,000 with no daily limit. Newsletters need a paid plan: one to 150 people is past the free day. Complaints must stay under 0.08% and bounces under 4% over the whole account ([policy](https://resend.com/legal/acceptable-use)), checked 25 December 2026 |
| Railway | $20 per month Pro including $20 usage; RAM $10/GB, CPU $20/vCPU, volume $0.15/GB monthly |
| Stripe | 2.9% + $0.30 per US card charge, plus 0.7% for Billing |
| Voyage AI `voyage-4-lite` | $0.02 per million tokens; the first 200 million free |

## 3. Estimated monthly cost per subscriber at full allowance

Assumptions: 3-minute calls with 4 exchanges per minute and cached prompts, 5,000-token
assistant instructions, and the monthly volumes shown in the table.
Claude costs about $0.019 per text exchange, $0.009 per email sorted, and $0.037 per call minute.

| | Essential | Professional | Executive | Premier |
|---|---|---|---|---|
| Price | $29.99 | $59.99 | $129.99 | $249.99 |
| Call minutes | 0 | 100 | 300 | 600 |
| Assistant exchanges / emails / SMS segments | 150 / 600 / 0 | 200 / 600 / 100 | 400 / 1,200 / 300 | 800 / 2,400 / 600 |
| Stripe | $1.38 | $2.46 | $4.98 | $9.30 |
| Twilio voice and relay | $0 | $7.85 | $23.55 | $47.10 |
| Claude | $8.28 | $12.91 | $29.48 | $59.00 |
| Number, 10DLC, SMS | $0 | $4.43 | $6.99 | $10.83 |
| **Estimated cost** | **$9.66** | **$27.65** | **$65.00** | **$126.23** |
| **Estimated margin** | **$20.33 (68%)** | **$32.34 (54%)** | **$64.99 (50%)** | **$123.76 (50%)** |

Premier was added on 23 December 2026. Text messages and email sorting are costed here but not built, so no plan may promise them yet.

Excludes hosting, support, taxes, refunds, one-time registration and transfer minutes.

- A call minute costs about **$0.115**. Extra minutes are priced at $0.35.
- Email volume is the main risk on Essential, so the plan needs an email allowance.
- Claude is the largest cost on every plan. Testing a smaller model for email sorting is the most promising saving; that is a quality decision for you to make with test results.

**Fixed cost:** roughly $30 per month of Railway usage for a small production setup (about 2.4 GB RAM, 0.3 average vCPU), before staging.

## 4. External constraints that affect the schedule

1. **Gmail.** Reading mail uses restricted scopes. Because our server handles the data, Google requires verification and an annual third-party security assessment. Verification can take several weeks, and the assessment fee needs a quote. Calendar access does not use Gmail's restricted scopes.
2. **Texting.** Each subscriber business sends as its own brand, so 10DLC registration belongs in onboarding. A sole proprietor brand is limited to one campaign and one number. Until approved, the product should notify by email.
3. **Outbound AI calls.** Generally require the recipient's prior consent. Consent capture was built with outbound calling (step 4.11), which stays off until the owner switches it on. Twilio also bills for telling a person from a voicemail on each call; look up the price before switching it on.

## 5. Sources

- [Twilio US voice pricing](https://www.twilio.com/en-us/voice/pricing/us), [SMS pricing](https://www.twilio.com/en-us/sms/pricing/us), [10DLC fees](https://support.twilio.com/hc/en-us/articles/1260803965530)
- [ConversationRelay reference](https://www.twilio.com/docs/voice/conversationrelay/conversationrelay-noun), [WebSocket messages](https://www.twilio.com/docs/voice/conversationrelay/websocket-messages)
- [Railway plans](https://docs.railway.com/pricing/plans), [Resend pricing](https://resend.com/pricing), [Stripe pricing](https://stripe.com/pricing), [Stripe Billing pricing](https://stripe.com/en-us/billing/pricing)
- [Google restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification)
- [FCC 24-17 on AI-generated voices](https://www.fcc.gov/document/fcc-makes-ai-generated-voices-robocalls-illegal)
- Claude prices: Anthropic model reference bundled with Claude Code, cached 3 November 2026
