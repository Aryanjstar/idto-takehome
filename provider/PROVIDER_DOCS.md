# Halden Corporate Data API v3 (partner docs, excerpt)

Base URL in this pack: `http://127.0.0.1:9000`

## Entity fetch

`POST /api/v3/entity/fetch`

Request body:

```json
{"brn": "27BRKN2014PC481"}
```

`brn` is the 15 character business registration number: 2 digit state code, 4 letter name block, 4 digit year of incorporation, 2 letter entity type (`PC` private company, `PB` public company, `LL` limited liability partnership), 3 digit serial.

Optional header `X-Call-Id`: a unique value per logical lookup. A repeat of the same `X-Call-Id` returns the first answer and is not charged again. Keys are scoped to your partner account: we remember every key your account has sent, whichever of your own customers it was for. A lookup with no key, or with a new one, is a new billable lookup. We store a key only once its answer has been delivered: if your request times out before you receive the answer, the key is not stored, so send the retry with a new `X-Call-Id`.

### Entity found (HTTP 200)

```json
{
  "state": "DONE",
  "entity": {"EntityName": "QUORVIN TEXTILES PRIVATE LIMITED", "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"},
  "ref": "HCD-PC481",
  "source": "HaldenCorporateData"
}
```

`IncorpDate` is `DD/MM/YYYY`.

### No entity (HTTP 200)

```json
{"state": "DONE", "entity": null, "note": "No entity on register", "source": "HaldenCorporateData"}
```

### Errors

| HTTP | Body | Meaning |
|---|---|---|
| 200 | `{"state": "FAILED", "code": "E117", "note": "..."}` | Registration number rejected |
| 200 | `{"state": "FAILED", "code": "E214", "note": "..."}` | The register could not serve this entity |
| 200 | `{"state": "FAILED", "code": "E388", "note": "..."}` plus `Retry-After` (seconds) | Too many requests |
| 5xx | varies | Service problem |

## Billing

We bill you for every lookup that returns `"state": "DONE"`, and for every request we throttle with `E388`: a throttled request still uses your quota.

## Test controls (mock only)

- `POST /_mode/{mode}` sets a mode for all later calls: `normal`, `slow`, `ratelimit`, `malformed`, `outage`, `flaky`.
- Header `X-Mock-Mode: <mode>` overrides the mode for one call.
- `GET /_usage` shows how many billable lookups we have counted.
- `POST /_reset` restores the defaults.
- Env vars: `MOCK_SEED` (default `61`), `MOCK_STALL_SECONDS` (default `14`).
