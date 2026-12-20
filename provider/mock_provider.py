"""Mock third-party company registry provider. Run: uvicorn provider.mock_provider:app --port 9000"""

import asyncio
import json
import os
import random
import re

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

MODES = ("normal", "slow", "ratelimit", "malformed", "outage", "flaky")
STALL_SECONDS = float(os.environ.get("MOCK_STALL_SECONDS", "14"))
SEED = int(os.environ.get("MOCK_SEED", "61"))
REG_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{4}[0-9]{4}[A-Z]{2}[0-9]{3}$")
NAMES = {"LL": "QUORVIN TEXTILES LLP", "PB": "QUORVIN TEXTILES LIMITED"}

app = FastAPI(title="Halden Corporate Data API (mock)")
state: dict = {}


def reset_state() -> None:
    state.update(mode="normal", rng=random.Random(SEED), billable_calls=0, seen={})


reset_state()


def record_for(reg_no: str) -> dict:
    if not REG_PATTERN.match(reg_no) or reg_no.startswith("00"):
        return {"state": "FAILED", "code": "E117", "note": "Registration number not recognised",
                "source": "HaldenCorporateData"}
    year, kind, serial = reg_no[6:10], reg_no[10:12], reg_no[12:]
    if serial == "310":
        return {"state": "DONE", "entity": None, "note": "No entity on register", "source": "HaldenCorporateData"}
    if serial == "777":
        return {"state": "FAILED", "code": "E214", "note": "Duplicate submission detected for this registration number",
                "source": "HaldenCorporateData"}
    status = "STRUCK_OFF" if serial == "555" else "LIVE"
    name = NAMES.get(kind, "QUORVIN TEXTILES PRIVATE LIMITED")
    if kind == "LL":
        entity = {"entity_name": name, "incorp_date": f"{year}-03-17", "entity_status": status}
    else:
        entity = {"EntityName": name, "IncorpDate": f"17/03/{year}", "EntityStatus": status}
    return {"state": "DONE", "entity": entity, "ref": f"HCD-{kind}{serial}", "source": "HaldenCorporateData"}


@app.post("/api/v3/entity/fetch")
async def fetch(request: Request, x_mock_mode: str | None = Header(None), x_call_id: str | None = Header(None)):
    mode = x_mock_mode or state["mode"]
    if mode == "outage":
        return Response("<html><body><h2>Service Unavailable</h2><p>Please try again shortly.</p></body></html>",
                        status_code=503, media_type="text/html")
    if mode == "ratelimit":
        state["billable_calls"] += 1
        return JSONResponse({"state": "FAILED", "code": "E388", "note": "Too many requests"},
                            status_code=429, headers={"Retry-After": "3"})
    if mode == "flaky" and state["rng"].random() < 0.4:
        return JSONResponse({"error": "bad gateway"}, status_code=502)
    try:
        payload = await request.json()
    except ValueError:
        payload = {}
    reg_no = str(payload.get("brn") or "").strip().upper() if isinstance(payload, dict) else ""
    if x_call_id and x_call_id in state["seen"]:
        body = state["seen"][x_call_id]
    else:
        body = record_for(reg_no)
        if body["state"] == "DONE":
            state["billable_calls"] += 1
        if x_call_id:
            state["seen"][x_call_id] = body
    await asyncio.sleep(STALL_SECONDS if mode == "slow" else state["rng"].uniform(0.04, 0.25))
    if mode == "malformed":
        return Response(json.dumps(body)[:40], status_code=200, media_type="application/json")
    return JSONResponse(body)


@app.post("/_mode/{mode}")
def set_mode(mode: str):
    if mode not in MODES:
        raise HTTPException(400, f"mode must be one of {MODES}")
    state["mode"] = mode
    return {"mode": mode}


@app.get("/_usage")
def usage():
    return {"billable_calls": state["billable_calls"], "mode": state["mode"]}


@app.post("/_reset")
def reset():
    reset_state()
    return {"ok": True}
