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
`--number` and `--reason`. The number stays in the Twilio account until you release it there.
