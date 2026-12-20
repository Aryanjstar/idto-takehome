"""Regression tests for ticket #5823. Each test fails on the original
service/app.py (kept as service/app_original.py) on a behaviour assertion
and passes on the fixed service. Before/after runs are in README.md.
"""

import logging

from tests.helpers import assert_envelope

ORG = {"X-Org-Id": "org_sorrel"}
LLP = {"registration_number": "33DNBR2017LL219", "director_name": "TANVI MARKANDE"}
FOUND = {"registration_number": "27BRKN2014PC481"}


def charges(service):
    return service.get("/charge-log", headers=ORG).json()


def test_llp_entity_shape_does_not_crash_or_double_charge(service):
    # Root cause 1: LLP entities use snake_case keys; the original read
    # entity["EntityName"], raised KeyError -> 500, and still charged.
    headers = {**ORG, "X-Submission-Id": "SRL-7430"}
    r = service.post("/screen", json=LLP, headers=headers)
    body = assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert body["data"] == {
        "registration_number": "33DNBR2017LL219",
        "entity_name": "QUORVIN TEXTILES LLP",
        "incorporated_on": "17/03/2017",  # /screen keeps DD/MM/YYYY
        "entity_status": "LIVE",
    }
    assert len(charges(service)) == 1


def test_provider_failure_is_not_billed(service):
    # Root cause 2: charge was booked in a finally block and FAILED answers
    # returned billed=true, so failed checks were charged.
    r = service.post("/screen", json={"registration_number": "24VRDL2019PC777"}, headers=ORG)
    assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert charges(service) == []


def test_retry_with_same_submission_id_replays_without_second_charge(service, provider):
    # Root cause 3: no idempotency. The customer's batch retries 4 times;
    # every retry was a fresh provider lookup and a fresh charge.
    headers = {**ORG, "X-Submission-Id": "SRL-7430"}
    first = service.post("/screen", json=LLP, headers=headers)
    for _ in range(4):
        retry = service.post("/screen", json=LLP, headers=headers)
        assert_envelope(retry, http_status=200, error_code=None, billed=False, replayed=True)
    assert_envelope(first, http_status=200, error_code=None, billed=True)
    assert len(charges(service)) == 1
    assert provider.get("/_usage").json()["billable_calls"] == 1


def test_same_submission_id_different_body_conflicts(service):
    headers = {**ORG, "X-Submission-Id": "SRL-1"}
    service.post("/screen", json=FOUND, headers=headers)
    r = service.post("/screen", json=LLP, headers=headers)
    assert_envelope(r, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)
    assert len(charges(service)) == 1


def test_malformed_registration_is_400_envelope_not_charged(service, provider):
    r = service.post("/screen", json={"registration_number": "bad"}, headers=ORG)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert charges(service) == []
    assert provider.get("/_usage").json()["billable_calls"] == 0


def test_missing_org_header_is_400_envelope(service):
    r = service.post("/screen", json=FOUND)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)


def test_registration_number_is_normalised_and_echoed(service):
    r = service.post("/screen", json={"registration_number": " 27brkn2014pc481 "}, headers=ORG)
    body = assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert body["data"]["registration_number"] == "27BRKN2014PC481"
    assert body["data"]["incorporated_on"] == "17/03/2014"


def test_provider_rejected_number_is_400_not_billed(service):
    r = service.post("/screen", json={"registration_number": "00BRKN2014PC481"}, headers=ORG)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert charges(service) == []


def test_throttled_is_429_not_billed(service, provider):
    provider.post("/_mode/ratelimit")
    r = service.post("/screen", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=429, error_code="REGISTRY_THROTTLED", billed=False)
    assert charges(service) == []


def test_outage_is_502_not_billed_and_error_not_remembered(service, provider):
    headers = {**ORG, "X-Submission-Id": "SRL-7442"}
    provider.post("/_mode/outage")
    r = service.post("/screen", json=LLP, headers=headers)
    assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert charges(service) == []
    provider.post("/_mode/normal")
    r = service.post("/screen", json=LLP, headers=headers)
    assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert len(charges(service)) == 1


def test_logs_never_contain_sensitive_data(service, caplog):
    with caplog.at_level(logging.INFO):
        service.post("/screen", json=LLP, headers=ORG)
    assert "33DNBR2017LL219" not in caplog.text
    assert "TANVI MARKANDE" not in caplog.text
    assert "HaldenCorporateData" not in caplog.text
