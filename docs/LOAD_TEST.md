# Load test (step 5.7)

20 callers talk to the assistant at the same time while five owners go through the site's pages. **Target (L6):** half of
the replies within 1.5 s and 95% within 2.5 s. Every page within one second.

```bash
cd backend && uv run python -m tests.load --minutes 1
```

It erases the test database, so don't run it together with `pytest` or `npm run e2e`. It ends with `PASS` or `MISSED` for
each target. Nothing leaves the computer and nothing costs money.

| Choice | Meaning |
|---|---|
| `--minutes 30` | the length the plan asks for |
| `--callers 20` | how many talk at once |
| `--claude-seconds 0.6` | how long the pretend Claude takes for each request, about half of the time |
| `--worker own` or `in-api` | background jobs in a process of their own (the default), or inside the site |

## What is real and what is pretend

- **Real:** the site as one process, the worker, PostgreSQL, Redis, sign-ins, the telephone WebSocket with signed
  requests, the assistant's tools, limits, and every record. One of the ten businesses has 5,000 customers and 10,000 past calls.
- **Pretend:** the callers, Claude and email. The pretend Claude waits as long as a real one might, now and then much longer.
- **An assumption:** 0.6 s a request for Claude. We have no measured figure. So the figure to rely on is **what the site adds**, which
  leaves the pretend Claude's time out. "Whole reply" is only as good as the assumption.
- **Left out:** the time Twilio takes to hear and to speak, the network, and Railway's slower or faster machine.

## Results

On the owner's MacBook (12 cores), 30 December 2026. Times in seconds.

| Run | Site adds: half, 95%, slowest | Whole reply: half, 95% | Slowest page | A password email behind other jobs: 95%, slowest |
|---|---|---|---|---|
| Before, 1 minute, jobs inside the site | 0.05, 0.08, 0.16 | 1.28, 1.74 | **2.24** | **48, over 60** |
| After, 1 minute, jobs inside the site | 0.07, 0.10, 0.22 | 1.27, 1.83 | 0.24 | 4.7, 7.8 |
| After, 1 minute, jobs in their own process | 0.07, 0.12, 0.22 | 1.30, 1.80 | 0.20 | 1.0, 1.0 |
| **After, 30 minutes, jobs in their own process** | **0.06, 0.10, 0.37** | **1.29, 1.81** | **0.36** | **0.5, 2.3** |

The 30 minutes held 902 calls and 5,412 replies. Every target was met, nothing failed, nobody heard "One moment", and memory didn't grow. The
site used 23% of one processor.

## What it found

1. **Jobs waited for each other.** They ran one at a time, and each call's summary takes seconds, so 20 calls held up everybody's emails for
   minutes. The worker now runs up to ten at once (three inside the site, where they share its database connections with live calls).
   Side by side, two limits could have been passed together: automations in a day and automatic emails in an hour. Each is now counted one
   at a time for a business. A business's calendar and QuickBooks jobs still take turns.
2. **A large business's customer list took two seconds,** though the same question took 0.02 s by itself. PostgreSQL had kept a plan made for
   small businesses on that connection. The app no longer keeps plans (`app/database.py`), which costs about 0.02 s in each reply.

## Not tested

- The real Claude under load. It costs money, so the owner is asked first.
- Railway's machine. The same test can run in the new environment before customers use it (step 5.10).
- How many calls at once the Twilio account allows. Only Twilio can say.
