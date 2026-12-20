"""Registry check service (fixed for ticket #5823; original in app_original.py).

POST /screen keeps its exact response shape, including incorporated_on as
DD/MM/YYYY, and /charge-log keeps its list shape. Everything else now follows
the Part 1 rules: envelope errors, validation before submission lookup,
replay/conflict per (org, submission), errors not remembered, charge exactly
when billed=true, scoped provider dedupe key, safe retries/timeouts, and no
sensitive data in logs. See docs/RCA.md for what was wrong.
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
from fastapi import FastAPI, Header, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from common.envelope import envelope

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE_PER_CHECK = 6.00
REG_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$")
ATTEMPT_TIMEOUT = 3.5
TOTAL_BUDGET = 11.0
MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (0.1, 0.3)
BREAKER_THRESHOLD = 5
BREAKER_COOLDOWN = 30.0

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("regcheck")

app = FastAPI(title="Registry check service")
http = httpx.Client(timeout=ATTEMPT_TIMEOUT)
LEDGER: list[dict] = []

_lock = threading.Lock()
_results: dict[tuple[str, str], dict] = {}
_inflight: dict[tuple[str, str], dict] = {}
_breaker = {"consecutive_failures": 0, "open_until": 0.0}


def _malformed(message: str) -> JSONResponse:
    return envelope("MALFORMED_REQUEST", message, billed=False)


def _fingerprint(body: dict, normalised_reg: str) -> str:
    canonical = dict(body)
    canonical["registration_number"] = normalised_reg
    return json.dumps(canonical, sort_keys=True, separators=(",", ":"), default=str)


def _parse_entity(entity) -> dict | None:
    """Accept both provider shapes (CamelCase DD/MM/YYYY and the LLP
    snake_case ISO shape that crashed the original); reject the rest."""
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
            incorporated = datetime.strptime(raw_date, fmt).date()
            break
        except ValueError:
            continue
    else:
        return None
    return {"entity_name": name,
            "incorporated_on": incorporated.strftime("%d/%m/%Y"),
            "entity_status": status}


def _record_provider_outcome(ok: bool) -> None:
    with _lock:
        if ok:
            _breaker["consecutive_failures"] = 0
            _breaker["open_until"] = 0.0
        else:
            _breaker["consecutive_failures"] += 1
            if _breaker["consecutive_failures"] >= BREAKER_THRESHOLD:
                _breaker["open_until"] = time.monotonic() + BREAKER_COOLDOWN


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
    return ("found", entity) if entity else ("failure", None)


def _call_provider(reg: str, call_id: str) -> tuple[str, dict | None]:
    """Same retry policy as the wrapper: never retry DONE, throttled, or a
    timeout (each could make the provider bill twice); retry provider
    5xx/connection/unusable answers with the same dedupe key in budget."""
    with _lock:
        if time.monotonic() < _breaker["open_until"]:
            return "down", None
    deadline = time.monotonic() + TOTAL_BUDGET
    attempt = 0
    while True:
        attempt += 1
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout", None
        try:
            resp = http.post(f"{PROVIDER_URL}/api/v3/entity/fetch", json={"brn": reg},
                             headers={"X-Call-Id": call_id},
                             timeout=min(ATTEMPT_TIMEOUT, remaining))
        except httpx.TimeoutException:
            _record_provider_outcome(False)
            return "timeout", None
        except httpx.HTTPError:
            _record_provider_outcome(False)
            outcome, entity = "failure", None
        else:
            outcome, entity = _interpret(resp)
            if outcome in ("found", "no_match", "malformed", "throttled"):
                _record_provider_outcome(True)
                return outcome, entity
            _record_provider_outcome(False)
        if attempt >= MAX_ATTEMPTS:
            return "failure", None
        backoff = BACKOFF_SECONDS[min(attempt - 1, len(BACKOFF_SECONDS) - 1)]
        if time.monotonic() + backoff >= deadline:
            return "failure", None
        time.sleep(backoff)


_ERRORS = {
    "malformed": (400, "MALFORMED_REQUEST", "The registration number was rejected."),
    "throttled": (429, "REGISTRY_THROTTLED", "The registry is busy. Please retry shortly."),
    "timeout": (504, "REGISTRY_TIMEOUT", "The registry did not answer in time."),
    "down": (503, "REGISTRY_DOWN", "The registry is unavailable. Please retry shortly."),
    "failure": (502, "REGISTRY_FAILURE", "The registry lookup could not be completed."),
}


def _execute(org_id: str, submission_id: str | None, reg: str) -> tuple[int, dict]:
    call_id = (hashlib.sha256(f"{org_id}\0{submission_id}".encode()).hexdigest()
               if submission_id else uuid.uuid4().hex)
    outcome, entity = _call_provider(reg, call_id)
    log.info("screen org=%s submission_id=%s outcome=%s", org_id, submission_id, outcome)
    if outcome == "found":
        body = {"status": "success", "error_code": None, "message": "Company found.",
                "data": {"registration_number": reg, **entity}, "billed": True}
    elif outcome == "no_match":
        body = {"status": "success", "error_code": "NO_MATCH",
                "message": "No company matches this registration number.",
                "data": None, "billed": True}
    else:
        status, code, message = _ERRORS[outcome]
        return status, {"status": "error", "error_code": code, "message": message,
                        "data": None, "billed": False}
    # Charge exactly once, only on a billed success. The original booked the
    # charge in a finally block, so crashes and failures were charged too.
    with _lock:
        LEDGER.append({"org_id": org_id, "submission_id": submission_id,
                       "amount": PRICE_PER_CHECK})
    log.info("charge_booked org=%s submission_id=%s amount=%.2f",
             org_id, submission_id, PRICE_PER_CHECK)
    return 200, body


@app.post("/screen")
async def check(request: Request):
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
    if ("director_name" in body and body["director_name"] is not None
            and not isinstance(body["director_name"], str)):
        return _malformed("director_name must be a string.")
    # Normalise once, before anything else uses the number. director_name is
    # accepted for compatibility but never sent to the provider or logged.
    reg = raw_reg.strip().upper()
    if not REG_PATTERN.match(reg):
        return _malformed("registration_number is not well formed.")
    return await run_in_threadpool(_check_sync, org_id, submission_id, body, reg)


def _check_sync(org_id, submission_id, body, reg):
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
                return JSONResponse(dict(stored["body"], billed=False, replayed=True),
                                    status_code=200)
            flight = _inflight.get(key)
            if flight is None:
                flight = {"event": threading.Event()}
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
                return JSONResponse(result, status_code=status)
            finally:
                with _lock:
                    _inflight.pop(key, None)
                flight["event"].set()
        flight["event"].wait(timeout=TOTAL_BUDGET + ATTEMPT_TIMEOUT)


@app.get("/charge-log")
def charges(x_org_id: str = Header(...)):
    return [row for row in LEDGER if row["org_id"] == x_org_id]
