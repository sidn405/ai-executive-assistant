# Connecting a real Twilio number

Step 2.7. Steps marked **You** are yours: they accept terms, spend money, or handle secrets. Never
paste a secret into a chat.

1. **You: accept Twilio's AI/ML Features Addendum** in the Twilio Console. ConversationRelay,
   which carries the live conversation, does not work without it.
2. **You: put the credentials in Railway.** On the `app` service, under Variables, add:
   - `TWILIO_ACCOUNT_SID` and `TWILIO_AUTH_TOKEN`, from the Console's account page. The auth
     token is needed to check that requests really come from Twilio.
   - `TELEPHONY_PROVIDER` set to `twilio`.
   - Optional: `TWILIO_API_KEY_SID` and `TWILIO_API_KEY_SECRET`, an API key used instead of
     the auth token for changing the number's settings.

   Railway redeploys the site. Its health check then lists no telephony mock.
3. **You, after agreeing the cost: buy one local number** with voice, in the Console under
   Phone Numbers. About $1.15 a month.
4. **You: make the "site is down" message.** In the Console, create a TwiML Bin and paste
   the contents of `deploy/twilio/unavailable.xml` into it. Copy the Bin's address.
5. **Connect the number to the business.** The business ID is under Settings > Calls. This
   sets the number's addresses at Twilio and records the change:

   ```bash
   railway ssh --service app python -m app.operator connect-number --business BUSINESS_ID --number +1XXXXXXXXXX --reason "Number for this business" --fallback-url TWIML_BIN_ADDRESS
   ```

6. **Real test calls, with your approval:** the acceptance script in [PHASE_2.md](PHASE_2.md),
   and 50 measured turns.

To measure replies after test calls (figures only, from our side):

```bash
railway logs --service app | scripts/reply-timings.py
```

If the site's address changes, run `move-number` with the same `--business`, `--number` and a `--reason`.

To stop calls reaching the business, run `release-number` with the same `--business`,
`--number` and `--reason`. A number you connected stays in the Twilio account until you release it
there. A number the app bought is given back to Twilio at once, for good, and its charge ends.

## Letting owners pick their own number

Step 5.6. Off until you turn it on, because each number costs about $1.15 a month.

1. **You: check the Twilio account is upgraded.** A trial account can't be relied on to buy numbers.
2. **You: check the API key**, if you use one. It needs permission to search, buy, change and release
   phone numbers. The auth token always can.
3. **You: add to the `app` service:**
   - `TWILIO_FALLBACK_URL`: the address of the TwiML Bin from step 4 above.
   - `PHONE_NUMBER_LIMIT`: the most numbers the app may hold, for every business together. Numbers
     you connected yourself don't count.

An owner then picks a number under Set up or Settings > Calls. Only a plan with call minutes that is
paid for allows it, once for each business.

**Know before you turn it on:**

- **While Stripe is in test mode, a test payment buys a real number.** Keep the limit very low there.
- A number goes on costing after a plan ends, so that a business that comes back keeps it. Run
  `release-number` to stop that. Erasing a business gives its number back by itself.
- If Twilio refuses, for instance for want of money in the account, or the limit is reached, you are
  emailed, if fault alerts are on.
