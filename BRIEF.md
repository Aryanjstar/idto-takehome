# Take-home: Provider integration and a customer escalation

Role: Full Stack Engineer (AI), fresher

We run business verification APIs for lenders and marketplaces. Most of our day is this: wrap a third-party data provider behind one clean API, keep that wrapper reliable when the provider misbehaves, and dig into customer escalations using logs and code. This exercise is a small version of a real week.

## Time and rules

- **Must-do core is about 6 hours. Total expected about 8. Stop at 9 hours and list what is left. We score what is there.** Note your real time spent.
- Deadline: 3 days from when this email was sent. Partial submissions are scored.
- Questions: reply to this email. We answer within one working day. If you cannot wait, decide, and write the assumption down.
- Python 3.11+. No paid keys, no network: the provider is a local mock in the starter pack. No frontend needed.
- AI tools are expected. You must be able to explain and change every line in a live call.
- All data is fake. Keep it that way.
- Work in a private GitHub repository, commit as you go, and push at the end of each Part. We read the history, so do not squash it. See Submission.

## Priorities

| Priority | Parts |
|---|---|
| Must do | 1 Wrapper, 2 Investigation, 3 Fix, 5 AI use log and stuck log, 6b RCA note, 6c Customer reply |
| Should do | 4 Reliability (timeouts, budget, retries), 6a API doc, waiting on an in-flight `X-Submission-Id` (Parts 1 and 3) |
| Bonus | 4 Fail fast when the provider is down (circuit breaker) |

Start with `starter/README.md` to run everything. Put your documents in `starter/docs/`. Your own `README.md` replaces the starter's `README.md` at the starter root.

## Part 1: Build the wrapper (must do)

Create `wrapper/app.py`, a FastAPI app named `app` that calls the provider (`provider/PROVIDER_DOCS.md`) and exposes our standard API. We start it with `PROVIDER_URL=http://127.0.0.1:9000 uvicorn wrapper.app:app --port 8001`.

`POST /v1/validate`

- Headers: `X-Org-Id` (required), `X-Submission-Id` (optional, see below).
- Body: `{"registration_number": "27BRKN2014PC481", "purpose": "vendor onboarding"}`. `purpose` is optional free text: never sent to the provider, never returned.
- Input check before any provider call: trim and uppercase `registration_number`, then it must match `^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$` (2 digit state code, 4 letter name block, 4 digit year, 2 letter entity type, 3 digit serial).

Every `/v1/validate` response uses `common/envelope.py`: exactly `status`, `error_code`, `message`, `data`, `billed`, plus `"replayed": true` on a replay (below). On a found company, `data` is:

```json
{"registration_number_masked": "27**********481",
 "entity_name": "QUORVIN TEXTILES PRIVATE LIMITED",
 "incorporated_on": "2014-03-17", "entity_status": "LIVE"}
```

- `registration_number_masked`: the first 2 and the last 3 characters stay, the 10 in between become `*`.
- `incorporated_on`: `YYYY-MM-DD`.

| Outcome | `error_code` | HTTP | `billed` |
|---|---|---|---|
| Company found | `null` | 200 | `true` |
| Number is well formed, provider has no such company | `NO_MATCH` | 200 | `true` |
| Our input check fails, `X-Org-Id` is missing, the body is missing, malformed or not JSON, or the provider rejects the number | `MALFORMED_REQUEST` | 400 | `false` |
| Same `X-Submission-Id` sent with a different body | `SUBMISSION_CONFLICT` | 409 | `false` |
| Provider throttles us | `REGISTRY_THROTTLED` | 429 | `false` |
| Provider reports an error, or its response is unusable | `REGISTRY_FAILURE` | 502 | `false` |
| Provider did not answer in time (Part 4) | `REGISTRY_TIMEOUT` | 504 | `false` |
| Provider is down and we fail fast without calling it (Part 4 bonus) | `REGISTRY_DOWN` | 503 | `false` |

Every error, including a missing header or a bad body, comes back inside the envelope, never as the framework's default error page.

**Billing.** A validation costs INR 6.00. We charge the customer exactly when `billed` is `true`. Record each charge and expose them at `GET /v1/billing` (header `X-Org-Id`, required; if it is missing, return the envelope with `MALFORMED_REQUEST` and HTTP 400). Billing is an internal read, so it returns plain JSON, not the envelope. Money values (`total` and each `amount`) are strings with two decimals:

```json
{"org_id": "org_demo", "currency": "INR", "total": "12.00",
 "charges": [{"submission_id": "s-1", "error_code": null, "amount": "6.00"},
             {"submission_id": null, "error_code": "NO_MATCH", "amount": "6.00"}]}
```

**Submission ids.** The key is the pair (`X-Org-Id`, `X-Submission-Id`): two customers may use the same submission id without seeing each other's results.

- A repeat of a successful validation (`error_code` `null` or `NO_MATCH`) with the same submission id and the same body (compared after trimming and uppercasing `registration_number`; every other field compared exactly) returns the original body with `"billed": false` and `"replayed": true`, and is not charged again. `billed` always means "this request was charged".
- Errors are not remembered: a repeat after an error is a fresh attempt and can succeed.
- The same submission id with any other body returns `SUBMISSION_CONFLICT`.
- Request validation (the `X-Org-Id` header, the body, our input check) runs before the submission id lookup: a repeat with a known submission id and an invalid request gets the 400, not a replay or `SUBMISSION_CONFLICT`.
- **Should do:** the same submission id while the first request is still in flight waits for it and returns its result as a replay: one charge in total. A request waiting on an in-flight submission id makes a fresh attempt if the first one errors.
- The provider bills every `"state": "DONE"` lookup it serves under a dedupe value it has not seen before (see its docs). Decide what dedupe value, if any, you send it, and write down why.

**Logs.** Never log a full registration number, a director name, or the provider's raw response body.

**Tests.** `pytest` offline, through the API, against the mock in-process. `tests/conftest.py` ships a ready `wrapper` fixture: it reloads `wrapper/app.py` for each test and points its module-level `http` (a sync `httpx.Client` you use for every provider call) and `PROVIDER_URL` at the in-process mock. Change it if you structure your code differently. Cover every row of the table that exists before Part 4; the timeout and offline rows are tested only if you do Part 4. Starlette's `TestClient` ignores timeouts, so to test a timeout use `httpx.MockTransport` (a handler that raises `httpx.ReadTimeout`), patch the transport, or start a real server in a thread.

## Part 2: Investigate the customer ticket (must do)

Read `support/ticket.md`. Then use `support/service.log` and `service/app.py` to find what actually happened. Find every root cause, and back each one with specific log lines and code. Write it up in `docs/RCA.md` (6b) and answer the customer in `docs/CUSTOMER_REPLY.md` (6c).

## Part 3: Fix the current service (must do)

Before you change anything, keep the original: commit it first, or copy it to `service/app_original.py`. Then patch `service/app.py` so the ticket cannot happen again.

- For each root cause, add a regression test that fails on the original code on an assertion about behaviour (status code, `billed`, the charges, the logs), not on an import or attribute error, and passes on yours. Paste both runs (before and after) in your README.
- Keep the `/screen` response shape exactly as it is today, including `incorporated_on` as `DD/MM/YYYY`.
- `/charge-log` stays as it is today (list shape, no change). Without `X-Org-Id` it answers as today, with FastAPI's 422 `detail`; if your fix for the 400 row covers the whole service and returns the 400 `MALFORMED_REQUEST` envelope there instead, that is accepted too.
- `tests/conftest.py` resets the mock provider and, of the service's state, only the charges `LEDGER`. Reset any state you add to `service/app.py` (a submission id cache, locks) in that fixture yourself.
- Trim and uppercase the registration number once, before anything else uses it. The response echoes that normalised `registration_number`.
- The Part 1 rules on billing, submission ids, logs and errors apply to `/screen` too (its body is `registration_number` plus an optional `director_name`). That includes the 400 row of the table: those cases return the envelope with `MALFORMED_REQUEST`. A replay may add `"replayed": true`; nothing else in the shape changes.

## Part 4: Make the wrapper reliable (should do, breaker is a bonus)

Inside the wrapper, keep it small:

- The provider normally answers in under 1 second. Give up on a single attempt after 3.5 seconds, and on the whole request after a total budget of 11 seconds.
- A retry policy. No retry may charge the customer twice or make the provider bill us twice. The provider bills us for every lookup that returns `"state": "DONE"` and for every request it throttles.
- Bonus: fail fast with `REGISTRY_DOWN` when the provider is down, instead of making every customer wait.

Show each behaviour with a test. Explain your choices (what you retry, how many times, and why) in the API doc or README.

## Part 5: AI use log and stuck log (must do)

`docs/AI_USE.md`, under one page:

- The 3 to 5 prompts that mattered most.
- At least one place the AI output was wrong or risky, and how you caught it.
- What you chose not to delegate to AI, and why.

`docs/STUCK_LOG.md`, under one page: the 2 or 3 moments you were stuck. For each: what you were trying to do, what you tried in order, how you got unstuck (or did not), and what you would try next. We compare it with your commit history.

## Part 6: Documentation

- **6a API doc (should do)**, `docs/API.md`: endpoints, headers, request and response examples, error codes, billing and retry behaviour, for a developer at a customer.
- **6b RCA note (must do)**, `docs/RCA.md`, for our engineers: timeline, impact (customers, calls, amount), root causes with evidence, fix, how we stop it recurring.
- **6c Customer reply (must do)**, `docs/CUSTOMER_REPLY.md`: the email we send to the customer, ready to paste, under 200 words. Plain, kind, concise. Say what happened, what we did, and what they should change on their side. Our customers buy our API, not our suppliers: never name the provider. No personal data.

## Submission

- Use a private GitHub repository holding the starter pack plus your work. Push at the end of each Part, not only once at the end.
- Share the repository with the reviewer account named in the email, then reply to the email with its link.
- We compare GitHub's own record of when each push arrived (it cannot be backdated) with your commit dates and `docs/STUCK_LOG.md`.
- Your `README.md` must cover: how to run everything, design decisions and assumptions, real time spent, and what is left.

## How we review

We run your tests and your wrapper against the mock in every mode, then read your code, documents and commit history. Then a 60 minute call, sharing your screen:

| Minutes | What |
|---|---|
| 5 | Setup: your repo running, mock and wrapper started |
| 15 | Hands on: debug a provider behaviour you have not seen before |
| 10 | Your own code, led by us: we pick the parts, you explain them and make one small change with a test |
| 20 | Questions on your investigation, choices and documents |
| 10 | Buffer |
