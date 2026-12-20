# Registry validation API

Base URL (local): `http://127.0.0.1:8001`

## POST /v1/validate
Headers: `X-Org-Id` (required), `X-Submission-Id` (optional, strongly
recommended: it makes retries safe).

```bash
curl -s localhost:8001/v1/validate -H 'Content-Type: application/json' \
  -H 'X-Org-Id: org_demo' -H 'X-Submission-Id: s-1' \
  -d '{"registration_number": "27BRKN2014PC481", "purpose": "vendor onboarding"}'
```

`registration_number` is trimmed and uppercased, then must match
`^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$`. `purpose` is optional free
text for your own records: it is never sent upstream and never returned.

Success (HTTP 200, billed INR 6.00):
```json
{"status": "success", "error_code": null, "message": "Company found.",
 "data": {"registration_number_masked": "27**********481",
          "entity_name": "QUORVIN TEXTILES PRIVATE LIMITED",
          "incorporated_on": "2014-03-17", "entity_status": "LIVE"},
 "billed": true}
```
No such company is also HTTP 200 with `error_code: "NO_MATCH"`,
`data: null`, `billed: true` — the lookup was performed.

Every response uses the same envelope. Errors have `data: null` and
`billed: false`:

| HTTP | error_code | Meaning | Retry? |
|---:|---|---|---|
| 400 | MALFORMED_REQUEST | Missing org header, bad JSON/body, malformed or rejected registration number | Fix the request |
| 409 | SUBMISSION_CONFLICT | Submission id already used with a different body | Use a new submission id |
| 429 | REGISTRY_THROTTLED | Registry throttled the lookup | Yes, later, same submission id |
| 502 | REGISTRY_FAILURE | Registry error or unusable answer | Yes, same submission id |
| 503 | REGISTRY_DOWN | Registry unavailable; we failed fast | Yes, later, same submission id |
| 504 | REGISTRY_TIMEOUT | Registry did not answer in time | Yes, same submission id |

## Idempotency and billing
Send a unique `X-Submission-Id` per logical check, scoped to your org.
Repeating a successful check with the same id and same body returns the
original result with `"billed": false, "replayed": true` and is not
charged again. The same id with a different body is 409. Errors are not
remembered, so retrying after an error is a fresh attempt. A duplicate
that arrives while the first is still in flight waits and replays its
result: one charge in total. `billed` always means "this request was
charged" (INR 6.00, only for found and NO_MATCH).

## GET /v1/billing
Header `X-Org-Id` required (missing: 400 envelope). Plain JSON:
```json
{"org_id": "org_demo", "currency": "INR", "total": "12.00",
 "charges": [{"submission_id": "s-1", "error_code": null, "amount": "6.00"},
             {"submission_id": null, "error_code": "NO_MATCH", "amount": "6.00"}]}
```
Money values are strings with two decimals.

## Reliability behaviour
Per-attempt timeout 3.5s, total budget 11s. We retry only registry
5xx/connection/unusable answers (up to 3 attempts, short backoff, same
upstream dedupe key), because those cannot have billed either side. We
never retry a completed lookup, a throttled request, or a timeout
internally: each could make the registry bill us twice for one customer
charge, so we return 429/504 and your retry with the same submission id
is the safe path. After repeated registry failures we fail fast with
503 for a short cooldown instead of making every caller wait.
