"""Part 1 wrapper: POST /v1/validate and GET /v1/billing.

Design notes (see docs/API.md and README.md for the long version):

* Every /v1/validate response is the standard envelope, including errors we
  detect ourselves (missing header, bad JSON, bad registration number).
  That is why the handler parses the raw request instead of declaring a
  pydantic body / required headers: FastAPI would answer those cases with
  its own 422 shape before our code ran.
* Request validation runs before the submission-id lookup, so a repeat with
  a known submission id but an invalid request gets the 400, not a replay.
* Only successful outcomes (found / NO_MATCH) are remembered for replay.
  Errors are not remembered, so a repeat after an error is a fresh attempt.
* We charge exactly when the envelope says billed=true. A replay is never
  charged again; billed always means "this request was charged".
* Provider dedupe (X-Call-Id): the provider remembers keys per partner
  account, across all of our customers, so the key must be scoped by us.
  With a submission id we send sha256(org_id + submission_id): stable for
  retries of the same logical lookup, different for two customers who happen
  to reuse a submission id, and it leaks neither id. Without a submission
  id there is no logical lookup to dedupe, so we send a fresh uuid per
  request (internal retries of that request reuse it). If our in-memory
  replay cache is lost (restart) and the customer repeats a submission, the
  provider returns its first answer without billing us again.
* Logs never contain a full registration number, a director name, the
  purpose, or the provider's raw body.
"""

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import datetime

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from common.envelope import envelope

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE = "6.00"
REG_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$")

# Part 4 budgets. The provider normally answers in under a second.
ATTEMPT_TIMEOUT = 3.5
TOTAL_BUDGET = 11.0
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (0.1, 0.3)
BREAKER_THRESHOLD = 5
BREAKER_COOLDOWN = 30.0

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("wrapper")

app = FastAPI(title="Registry validation wrapper")
http = httpx.Client(timeout=ATTEMPT_TIMEOUT)

# In-memory state. A real deployment would put charges and submission
# results in a database with a unique (org_id, submission_id) constraint;
# the locking here keeps the same invariants within one process.
_lock = threading.Lock()
_charges: list[dict] = []  # {org_id, submission_id, error_code, amount}
_results: dict[tuple[str, str], dict] = {}  # (org, submission) -> {fingerprint, body}
_inflight: dict[tuple[str, str], dict] = {}  # (org, submission) -> {fingerprint, event, body}
_breaker = {"consecutive_failures": 0, "open_until": 0.0}


def _malformed(message: str) -> JSONResponse:
    return envelope("MALFORMED_REQUEST", message, billed=False)


def _fingerprint(body: dict, normalised_reg: str) -> str:
    """Canonical form of the request body for replay/conflict comparison.

    registration_number is compared after trim/uppercase; every other field
    (including purpose) is compared exactly.
    """
    canonical = dict(body)
    canonical["registration_number"] = normalised_reg
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)


def _parse_entity(entity) -> dict | None:
    """Normalise the provider entity, or None if it is unusable.

    The provider uses two shapes in the wild: CamelCase keys with a
    DD/MM/YYYY date for companies, and snake_case keys with an ISO date
    for LLPs. Accept both; reject anything else as an unusable response
    instead of crashing (that crash is ticket #5823).
    """
    if not isinstance(entity, dict):
        return None
    name = entity.get("EntityName") or entity.get("entity_name")
    status = entity.get("EntityStatus") or entity.get("entity_status")
    raw_date = entity.get("IncorpDate") or entity.get("incorp_date")
    if not (isinstance(name, str) and name and isinstance(status, str) and status
            and isinstance(raw_date, str)):
        return None
    for fmt in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            incorporated = datetime.strptime(raw_date, fmt).date().isoformat()
            break
        except ValueError:
            continue
    else:
        return None
    return {"entity_name": name, "incorporated_on": incorporated, "entity_status": status}


def _breaker_open() -> bool:
    with _lock:
        return time.monotonic() < _breaker["open_until"]


def _record_provider_outcome(ok: bool) -> None:
    with _lock:
        if ok:
            _breaker["consecutive_failures"] = 0
            _breaker["open_until"] = 0.0
        else:
            _breaker["consecutive_failures"] += 1
            if _breaker["consecutive_failures"] >= BREAKER_THRESHOLD:
                _breaker["open_until"] = time.monotonic() + BREAKER_COOLDOWN


def _call_provider(reg: str, call_id: str) -> tuple[str, dict | None]:
    """Call the provider. Returns (outcome, entity) where outcome is one of
    found / no_match / malformed / throttled / failure / timeout / down.

    Retry policy (Part 4): no retry may bill either side twice.
    * DONE answers are never retried (the provider billed them).
    * Throttled (E388) is never retried by us: the provider bills throttled
      requests too, so an internal retry that then succeeded would make the
      provider bill us twice for one customer charge. We return 429 and the
      customer may retry later with the same submission id (errors are not
      remembered).
    * A timeout is never retried: the provider only stores the dedupe key
      once its answer is delivered, so after a timeout we cannot prove the
      first lookup was not billed. We return 504.
    * Provider 5xx / connection errors / unusable bodies are retried up to
      MAX_ATTEMPTS with the same X-Call-Id, inside the total budget. Those
      responses are not billable DONE/throttled answers, and if the first
      attempt did complete provider-side, the dedupe key returns its first
      answer without a second provider charge.
    """
    deadline = time.monotonic() + TOTAL_BUDGET
    if _breaker_open():
        return "down", None
    attempt = 0
    while True:
        attempt += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout", None
        try:
            resp = http.post(
                f"{PROVIDER_URL}/api/v3/entity/fetch",
                json={"brn": reg},
                headers={"X-Call-Id": call_id},
                timeout=min(ATTEMPT_TIMEOUT, remaining),
            )
        except httpx.TimeoutException:
            _record_provider_outcome(False)
            return "timeout", None
        except httpx.HTTPError:
            _record_provider_outcome(False)
            outcome = "failure"
        else:
            outcome, entity = _interpret(resp)
            if outcome in ("found", "no_match", "malformed", "throttled"):
                _record_provider_outcome(True)
                return outcome, entity
            _record_provider_outcome(False)
        # outcome == "failure": retry only within attempts and budget.
        if attempt >= MAX_ATTEMPTS:
            return "failure", None
        backoff = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)]
        if time.monotonic() + backoff >= deadline:
            return "failure", None
        time.sleep(backoff)


def _interpret(resp: httpx.Response) -> tuple[str, dict | None]:
    if resp.status_code == 429:
        return "throttled", None
    if resp.status_code != 200:
        return "failure", None
    try:
        body = resp.json()
    except ValueError:
        return "failure", None
    if not isinstance(body, dict):
        return "failure", None
    state = body.get("state")
    if state == "FAILED":
        code = body.get("code")
        if code == "E117":
            return "malformed", None
        if code == "E388":
            return "throttled", None
        return "failure", None
    if state != "DONE" or "entity" not in body:
        return "failure", None
    if body["entity"] is None:
        return "no_match", None
    entity = _parse_entity(body["entity"])
    if entity is None:
        return "failure", None
    return "found", entity


def _execute(org_id: str, submission_id: str | None, reg: str) -> tuple[int, dict]:
    """Run one fresh validation. Returns (http_status, envelope_body).

    Charges and stores the result for replay only on success.
    """
    if submission_id:
        call_id = hashlib.sha256(f"{org_id}\0{submission_id}".encode()).hexdigest()
    else:
        call_id = uuid.uuid4().hex
    outcome, entity = _call_provider(reg, call_id)
    log.info("validate org=%s submission_id=%s outcome=%s", org_id, submission_id, outcome)
    if outcome == "found":
        data = {"registration_number_masked": f"{reg[:2]}{'*' * 10}{reg[-3:]}", **entity}
        # Keep the documented key order: masked, name, date, status.
        data = {
            "registration_number_masked": data["registration_number_masked"],
            "entity_name": entity["entity_name"],
            "incorporated_on": entity["incorporated_on"],
            "entity_status": entity["entity_status"],
        }
        body = {"status": "success", "error_code": None, "message": "Company found.",
                "data": data, "billed": True}
    elif outcome == "no_match":
        body = {"status": "success", "error_code": "NO_MATCH",
                "message": "No company matches this registration number.",
                "data": None, "billed": True}
    elif outcome == "malformed":
        return 400, {"status": "error", "error_code": "MALFORMED_REQUEST",
                     "message": "The registration number was rejected.",
                     "data": None, "billed": False}
    elif outcome == "throttled":
        return 429, {"status": "error", "error_code": "REGISTRY_THROTTLED",
                     "message": "The registry is busy. Please retry shortly.",
                     "data": None, "billed": False}
    elif outcome == "timeout":
        return 504, {"status": "error", "error_code": "REGISTRY_TIMEOUT",
                     "message": "The registry did not answer in time.",
                     "data": None, "billed": False}
    elif outcome == "down":
        return 503, {"status": "error", "error_code": "REGISTRY_DOWN",
                     "message": "The registry is unavailable. Please retry shortly.",
                     "data": None, "billed": False}
    else:
        return 502, {"status": "error", "error_code": "REGISTRY_FAILURE",
                     "message": "The registry lookup could not be completed.",
                     "data": None, "billed": False}
    with _lock:
        _charges.append({"org_id": org_id, "submission_id": submission_id,
                         "error_code": body["error_code"], "amount": PRICE})
    return 200, body


@app.post("/v1/validate")
async def validate(request: Request):
    org_id = request.headers.get("x-org-id")
    if not org_id:
        return _malformed("X-Org-Id header is required.")
    submission_id = request.headers.get("x-submission-id") or None
    try:
        body = await request.json()
    except Exception:
        return _malformed("Request body must be JSON.")
    if not isinstance(body, dict):
        return _malformed("Request body must be a JSON object.")
    raw_reg = body.get("registration_number")
    if not isinstance(raw_reg, str):
        return _malformed("registration_number is required and must be a string.")
    if "purpose" in body and body["purpose"] is not None and not isinstance(body["purpose"], str):
        return _malformed("purpose must be a string.")
    reg = raw_reg.strip().upper()
    if not REG_PATTERN.match(reg):
        return _malformed("registration_number is not well formed.")

    # Validation is done; only now look at the submission id. The provider
    # call and any in-flight wait are blocking, so run them in the threadpool
    # rather than stalling the event loop for every other request.
    return await run_in_threadpool(_validate_sync, org_id, submission_id, body, reg)


def _validate_sync(org_id, submission_id, body, reg):
    if not submission_id:
        status, result = _execute(org_id, None, reg)
        return JSONResponse(result, status_code=status)

    key = (org_id, submission_id)
    fingerprint = _fingerprint(body, reg)
    while True:
        with _lock:
            stored = _results.get(key)
            if stored is not None:
                if stored["fingerprint"] != fingerprint:
                    return envelope(
                        "SUBMISSION_CONFLICT",
                        "This submission id was already used with a different request.",
                        billed=False)
                replay = dict(stored["body"], billed=False, replayed=True)
                return JSONResponse(replay, status_code=200)
            flight = _inflight.get(key)
            if flight is None:
                flight = {"fingerprint": fingerprint, "event": threading.Event(), "body": None}
                _inflight[key] = flight
                leader = True
            else:
                leader = False
        if leader:
            try:
                status, result = _execute(org_id, submission_id, reg)
                if status == 200:
                    with _lock:
                        _results[key] = {"fingerprint": fingerprint, "body": result}
                        flight["body"] = result
                return JSONResponse(result, status_code=status)
            finally:
                with _lock:
                    _inflight.pop(key, None)
                flight["event"].set()
        # Another request with this submission id is in flight: wait for it.
        # If it succeeded we loop and replay/conflict from the stored result;
        # if it errored nothing was stored and we make a fresh attempt.
        flight["event"].wait(timeout=TOTAL_BUDGET + ATTEMPT_TIMEOUT)


@app.get("/v1/billing")
async def billing(request: Request):
    org_id = request.headers.get("x-org-id")
    if not org_id:
        return _malformed("X-Org-Id header is required.")
    with _lock:
        charges = [dict(c) for c in _charges if c["org_id"] == org_id]
    total = sum(int(c["amount"].replace(".", "")) for c in charges)
    return {
        "org_id": org_id,
        "currency": "INR",
        "total": f"{total // 100}.{total % 100:02d}",
        "charges": [
            {"submission_id": c["submission_id"], "error_code": c["error_code"],
             "amount": c["amount"]}
            for c in charges
        ],
    }
