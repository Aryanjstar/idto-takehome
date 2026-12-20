# Provider integration and a customer escalation — take-home

Full Stack Engineer (AI) take-home: a new registry validation wrapper
(Part 1), investigation of ticket #5823 (Part 2), fix for the current
service (Part 3), reliability (Part 4), and docs (Parts 5–6 in `docs/`).

## Run everything
Python 3.11+, offline. The provider is the local mock in the starter pack.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export PYTHONDONTWRITEBYTECODE=1

uvicorn provider.mock_provider:app --port 9000                            # terminal 1: mock provider
PROVIDER_URL=http://127.0.0.1:9000 uvicorn service.app:app --port 8000    # terminal 2: fixed service
PROVIDER_URL=http://127.0.0.1:9000 uvicorn wrapper.app:app --port 8001    # terminal 3: wrapper
pytest                                                                     # 42 tests, no servers needed
```

Try it:
```bash
curl -s localhost:8001/v1/validate -H 'Content-Type: application/json' \
  -H 'X-Org-Id: org_demo' -H 'X-Submission-Id: s-1' \
  -d '{"registration_number": "27BRKN2014PC481", "purpose": "vendor onboarding"}'
curl -s localhost:8001/v1/billing -H 'X-Org-Id: org_demo'
curl -s localhost:8000/screen -H 'Content-Type: application/json' \
  -H 'X-Org-Id: org_sorrel' -H 'X-Submission-Id: SRL-7430' \
  -d '{"registration_number": "33DNBR2017LL219"}'
curl -s localhost:8000/charge-log -H 'X-Org-Id: org_sorrel'
curl -s -X POST localhost:9000/_mode/slow   # also: ratelimit, malformed, outage, flaky, normal
```

## Layout
| Path | What |
|---|---|
| `wrapper/app.py` | Part 1+4: `POST /v1/validate`, `GET /v1/billing` |
| `service/app.py` | Part 3: fixed `POST /screen`, `GET /charge-log` |
| `service/app_original.py` | Original service, kept for before/after |
| `docs/RCA.md` | Part 6b investigation with log evidence and refunds |
| `docs/CUSTOMER_REPLY.md` | Part 6c reply (161 words) |
| `docs/API.md` | Part 6a customer API doc |
| `docs/AI_USE.md`, `docs/STUCK_LOG.md` | Part 5 logs |
| `tests/test_wrapper.py` | Wrapper API tests incl. timeout/retry/breaker/in-flight |
| `tests/test_service_regression.py` | Ticket #5823 regression tests |

## Design decisions and assumptions
- **Envelope everywhere.** Handlers parse the raw request instead of
  declaring a pydantic body/required headers, because FastAPI would
  otherwise answer missing-header/bad-JSON cases with its own 422 shape.
  Validation runs before the submission-id lookup.
- **Charge exactly when `billed=true`** (found or NO_MATCH, INR 6.00).
  Replays are `billed: false, replayed: true`; errors are never
  remembered, so a retry after an error is a fresh attempt.
- **Idempotency key is (org, submission_id).** Same id + same body
  (registration compared after trim/uppercase, other fields exactly)
  replays; different body is 409. In-flight duplicates wait and replay:
  one charge in total.
- **Provider dedupe key:** `sha256(org_id + submission_id)` when a
  submission id is present, else a fresh uuid per logical request
  (internal retries reuse it). Provider keys are scoped to our partner
  account across all customers, so the org must be part of the key or
  two customers reusing a submission id would collide; hashing avoids
  leaking either id. If our replay cache is lost on restart, the
  provider still returns its first answer without billing us again.
- **Both provider entity shapes** are accepted (CamelCase DD/MM/YYYY
  and LLP snake_case ISO date — the latter crashed the old service);
  anything else is a 502, never a crash and never charged.
- **Retries (Part 4):** 3.5s per attempt, 11s total budget, up to 3
  attempts only for provider 5xx/connection/unusable answers, with the
  same dedupe key. Never retry a DONE answer, a throttled request
  (provider bills throttled requests), or a timeout (dedupe key is only
  stored once the answer is delivered, so we cannot prove the first
  lookup was not billed). Those return 429/504 for the customer's
  idempotent retry. Circuit breaker: after 5 consecutive provider
  failures, fail fast with 503 `REGISTRY_DOWN` for 30s.
- **State is in-memory** (charges, replay cache, breaker) with locks.
  Production would use a database with a unique (org, submission_id)
  constraint and an outbox for charges; the invariants are the same.
- `purpose`/`director_name` are accepted but never sent upstream,
  returned, or logged. Logs contain org, submission id and outcome only.
- `/screen` keeps its exact shape and DD/MM/YYYY date; `/charge-log`
  keeps its list shape. Without `X-Org-Id`, `/screen` returns the 400
  envelope; `/charge-log` still returns FastAPI's 422 as before.

## Regression tests: before and after (Part 3)
`tests/test_service_regression.py` against the original service
(`service/app_original.py` behaviour, captured before the fix):

```
FAILED tests/test_service_regression.py::test_llp_entity_shape_does_not_crash_or_double_charge
FAILED tests/test_service_regression.py::test_provider_failure_is_not_billed
FAILED tests/test_service_regression.py::test_retry_with_same_submission_id_replays_without_second_charge
FAILED tests/test_service_regression.py::test_same_submission_id_different_body_conflicts
FAILED tests/test_service_regression.py::test_malformed_registration_is_400_envelope_not_charged
FAILED tests/test_service_regression.py::test_missing_org_header_is_400_envelope
FAILED tests/test_service_regression.py::test_registration_number_is_normalised_and_echoed
FAILED tests/test_service_regression.py::test_provider_rejected_number_is_400_not_billed
FAILED tests/test_service_regression.py::test_throttled_is_429_not_billed
FAILED tests/test_service_regression.py::test_outage_is_502_not_billed_and_error_not_remembered
FAILED tests/test_service_regression.py::test_logs_never_contain_sensitive_data
11 failed, 1 warning in 1.80s
```

After the fix, regression + smoke tests:
```
14 passed, 11 warnings in 2.67s
```
Full suite: `42 passed` (28 wrapper, 11 regression, 3 starter smoke).
Warnings are the expected Starlette/httpx deprecation warnings noted in
the starter pack.

## Time spent
AI-assisted pair build in one focused session on 20 Dec 2026, planned
end-to-end first, then built and committed part by part. Real elapsed
working time was well under the brief's 6–8 hour human estimate because
of AI assistance (see `docs/AI_USE.md`); I reviewed every part and can
explain and change each line live. Log analysis, RCA numbers and refund
amounts were computed from `support/service.log`, not estimated.

## What is left / not done
- No persistent storage, auth, or rate limiting of our own; in-memory
  state only (see assumptions).
- Circuit breaker is simple (consecutive-failure count + cooldown, no
  half-open probe limit).
- Refunds identified in the RCA (INR 258.00 total) still need to be
  issued by whoever owns billing; the customer reply is ready to send.
- Repository sharing/submission reply to the reviewer is handled
  outside this repo.
