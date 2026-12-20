# RCA — Ticket #5823: "Registry check API down every night"

## Summary
The API was not down at night and there is no nightly maintenance. Three
defects in our service, amplified by the customer's (reasonable) retry
policy, produced the failures and the over-charging:

1. **LLP responses crashed the handler.** For LLP (`LL`) registration
   numbers the upstream registry returns snake_case keys
   (`entity_name`, `incorp_date` as ISO date, `entity_status`) instead of
   the CamelCase shape (`EntityName`, `IncorpDate` as DD/MM/YYYY,
   `EntityStatus`) the code assumed. `entity["EntityName"]` raised
   `KeyError`, FastAPI returned 500.
2. **We charged for failures.** The charge was booked in a `finally`
   block, so it ran on crashes too, and upstream `FAILED` answers were
   returned with `billed: true`. Every 500 and every such 502 was charged.
3. **No idempotency.** `X-Submission-Id` was logged but never used, and
   no dedupe key was sent upstream. The customer's client retries a failed
   call up to 4 more times, so one failing business became 5 requests,
   5 upstream lookups and, where defect 2 applied, 5 charges.

A fourth, separate cause of failed calls was upstream unavailability:
four windows where the registry returned HTTP 503 HTML. Those we mapped to
502 `REGISTRY_FAILURE` with `billed: false` and did not charge — correct
billing, but with no timeout discipline, backoff or circuit breaker on our
side, each window still burned the customer's full 5 attempts.

It looked like a night problem because Sorrel only calls from an overnight
batch, and the failing inputs (LLPs, one duplicate-flagged number, upstream
outage windows) happened to be in those batches. The same LLP crash also
hit another customer in daytime on Fri 27 Nov (11:02 and 13:52), which
rules out a maintenance window.

## Evidence (support/service.log, 521 lines, 25–27 Nov)
Counted from the log: 95 requests, 47 unique (org, submission_id) pairs,
75 charges booked (INR 450.00 at INR 6.00 each). Responses: 32× 200,
32× 500, 31× 502. Only the 32 successes should have been charged
(INR 192.00); **43 charges (INR 258.00) were for failed checks.**

| Batch | Requests | Unique submissions | Charged | 200 | 500 (charged) | 502 charged | 502 uncharged |
|---|---:|---:|---:|---:|---:|---:|---:|
| Sorrel Thu 26 Nov 00:50–03:27 | 28 | 16 | 18 | 13 | 0 | 5 | 10 |
| Sorrel Fri 27 Nov 00:54–03:47 | 54 | 18 | 44 | 9 | 30 | 5 | 10 |
| Other customer, daytime | 13 | 13 | 13 | 10 | 2 | 1 | 0 |

Friday's "44 charged checks for 18 businesses" reconciles exactly:
9 successes + 30 charged 500s + 5 charged 502s = 44. The other 10 Friday
requests were upstream-outage 502s and were not charged.

Specific evidence:
- First LLP crash, log lines 132–140 (27 Nov 01:03:58): request
  `SRL-7424`, upstream 200 with snake_case entity, `charge_booked`, then
  `KeyError: 'EntityName'` at `service/app.py` line 63, access log 500.
  All 32 snake_case upstream answers produced a charged 500; all 30
  CamelCase answers and 2 no-match answers produced a charged 200.
- Ticket example `SRL-7430` (LLP): 5 attempts 01:22:09–01:22:14
  (lines 181–225), 5× 500, 5 charges for one business.
- Ticket example `SRL-7442` (LLP): 5 attempts 02:02:52–02:02:58
  (lines 279–293), upstream 503 HTML each time, 5× 502, no charges.
  This one never reached the LLP parsing code.
- Upstream outage windows (503 HTML, 20 requests, 4 submissions × 5
  retries): 26 Nov 02:04 and 02:13; 27 Nov 02:02 and 02:13.
- `FAILED`/`E214` answers: 11 requests, all returned 502 with
  `billed: true` and charged — one submission retried 5× on Thu
  (`SRL-7332`, lines 64–83), the same registration number 5× on Fri
  (`SRL-7451`), and once for the other customer. The upstream note says
  "Duplicate submission detected for this registration number"; we neither
  sent a dedupe key nor distinguished error codes, so a rejected lookup
  was billed like a completed one.
- 12 submissions were each attempted exactly 5 times (initial + 4
  retries, ~1s apart, matching the ticket); 8 of them were charged on
  every attempt. No submission was ever replayed.
- Logs also contained full registration numbers, director names and raw
  upstream bodies on all 95 requests — a data-handling defect in its own
  right, fixed alongside.

## Root causes in code (original service/app.py)
- Line 63 assumed one upstream entity shape; no validation of the
  upstream body, so a shape change became an unhandled 500.
- Lines 57–69: `book_charge` in `finally`, and `source_fault(billed=True)`
  for `FAILED` — charging was disconnected from outcome.
- `x_submission_id` was never stored or checked; no `X-Call-Id` dedupe
  key was sent upstream, so retries re-ran and re-billed both sides.
- No input validation or normalisation, no mapping of upstream error
  codes (rejected vs throttled vs failure), a 45s client timeout, and
  framework-default 422 errors instead of the envelope.

## Impact and refunds
- Sorrel Capital: 40 improper charges = **INR 240.00** to refund
  (35 on Fri, 5 on Thu). 22 of their 34 unique submissions over the two
  nights ultimately failed; every LLP in Friday's batch failed.
- One other customer: 3 improper charges = **INR 18.00** to refund.
- Total improper charges in the log window: **INR 258.00**. We were also
  billed upstream for repeat DONE lookups caused by retries with no
  dedupe key; that cost is ours, not the customers'.

## Fix (Part 3, service/app.py; original kept as service/app_original.py)
- Parse both upstream entity shapes and both date formats; anything else
  is a 502 envelope, never a crash. `/screen` shape and DD/MM/YYYY date
  are unchanged.
- Charge exactly once, only on a billed success (found or NO_MATCH).
- Idempotency per (org, submission_id): replay returns the original body
  with `billed: false, replayed: true`; different body is 409; errors are
  not remembered; in-flight duplicates wait and replay. A scoped dedupe
  key `sha256(org + submission_id)` is sent upstream.
- Validation/normalisation before lookup, envelope errors (400/409/429/
  502/503/504), upstream error-code mapping, 3.5s attempt timeout, 11s
  budget, retries only where neither side can be billed twice, circuit
  breaker, and no sensitive data in logs.
- 11 regression tests (tests/test_service_regression.py) fail on the
  original and pass on the fix; before/after runs are in README.md.

## Preventing recurrence
- Contract tests against both upstream entity shapes and every upstream
  error code; alert on 5xx rate and on charges booked for non-200
  responses (that ratio must be zero).
- Reconcile charges against successful responses daily; refund
  automatically if they diverge.
- Treat upstream shape changes as expected: validate before use, fail
  closed with an envelope, never charge on an unusable answer.
