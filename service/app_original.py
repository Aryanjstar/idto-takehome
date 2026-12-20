"""Current production integration (v2): POST /screen, one charge per registry check."""

import logging
import os
import time

import httpx
from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel

PROVIDER_URL = os.environ.get("PROVIDER_URL", "http://127.0.0.1:9000")
PRICE_PER_CHECK = 6.00

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("regcheck")

app = FastAPI(title="Registry check service v2")
http = httpx.Client(timeout=45)
LEDGER: list[dict] = []


class CheckRequest(BaseModel):
    registration_number: str
    director_name: str | None = None


def book_charge(org_id: str, submission_id: str | None) -> None:
    LEDGER.append({"org_id": org_id, "submission_id": submission_id, "amount": PRICE_PER_CHECK})
    log.info("charge_booked org=%s submission_id=%s amount=%.2f", org_id, submission_id, PRICE_PER_CHECK)


def source_fault(billed: bool) -> JSONResponse:
    return JSONResponse(
        {"status": "error", "error_code": "REGISTRY_FAILURE", "message": "The registry lookup could not be completed.",
         "data": None, "billed": billed},
        status_code=502,
    )


@app.post("/screen")
def check(req: CheckRequest, x_org_id: str = Header(...), x_submission_id: str | None = Header(None)):
    log.info("request received org=%s submission_id=%s registration_number=%s director_name=%s",
             x_org_id, x_submission_id, req.registration_number, req.director_name)
    started = time.monotonic()
    resp = http.post(f"{PROVIDER_URL}/api/v3/entity/fetch", json={"brn": req.registration_number})
    log.info("source_reply http=%s elapsed_ms=%d body=%s",
             resp.status_code, (time.monotonic() - started) * 1000, resp.text)
    if resp.status_code != 200:
        return source_fault(billed=False)
    body = resp.json()
    try:
        if body.get("state") == "FAILED":
            return source_fault(billed=True)
        entity = body.get("entity")
        if entity is None:
            return {"status": "success", "error_code": "NO_MATCH",
                    "message": "No company matches this registration number.", "data": None, "billed": True}
        return {
            "status": "success",
            "error_code": None,
            "message": "Company found.",
            "data": {"registration_number": req.registration_number, "entity_name": entity["EntityName"],
                     "incorporated_on": entity["IncorpDate"], "entity_status": entity["EntityStatus"]},
            "billed": True,
        }
    finally:
        book_charge(x_org_id, x_submission_id)


@app.get("/charge-log")
def charges(x_org_id: str = Header(...)):
    return [row for row in LEDGER if row["org_id"] == x_org_id]
