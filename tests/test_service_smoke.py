import json

from common.envelope import envelope
from tests.helpers import assert_envelope

HEADERS = {"X-Org-Id": "org_demo", "X-Submission-Id": "SUB-1"}


def test_check_happy_path(service):
    response = service.post("/screen", json={"registration_number": "27BRKN2014PC481"}, headers=HEADERS)
    body = assert_envelope(response, http_status=200, error_code=None, billed=True)
    assert body["data"]["entity_name"] == "QUORVIN TEXTILES PRIVATE LIMITED"
    assert len(service.get("/charge-log", headers=HEADERS).json()) == 1


def test_provider_mode_switch(provider):
    provider.post("/_mode/outage")
    assert provider.post("/api/v3/entity/fetch", json={"brn": "27BRKN2014PC481"}).status_code == 503


def test_envelope_billed_and_replayed():
    first = envelope(None, "Found.", {"k": "v"})
    replay = envelope(None, "Found.", {"k": "v"}, billed=False, replayed=True)
    assert first.status_code == replay.status_code == 200
    assert json.loads(first.body) == {"status": "success", "error_code": None, "message": "Found.",
                                      "data": {"k": "v"}, "billed": True}
    assert json.loads(replay.body) == {**json.loads(first.body), "billed": False, "replayed": True}
