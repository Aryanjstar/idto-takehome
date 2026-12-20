import json
import logging
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import wrapper.app as wrapper_app
from tests.helpers import assert_envelope

ORG = {"X-Org-Id": "org_demo"}
FOUND = {"registration_number": "27BRKN2014PC481", "purpose": "vendor onboarding"}


def billing(wrapper, org="org_demo"):
    return wrapper.get("/v1/billing", headers={"X-Org-Id": org}).json()


def test_found_company_masked_and_billed(wrapper):
    r = wrapper.post("/v1/validate", json=FOUND, headers={**ORG, "X-Submission-Id": "s-1"})
    body = assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert body["data"] == {
        "registration_number_masked": "27**********481",
        "entity_name": "QUORVIN TEXTILES PRIVATE LIMITED",
        "incorporated_on": "2014-03-17",
        "entity_status": "LIVE",
    }
    assert billing(wrapper) == {
        "org_id": "org_demo", "currency": "INR", "total": "6.00",
        "charges": [{"submission_id": "s-1", "error_code": None, "amount": "6.00"}],
    }


def test_llp_snake_case_entity_and_iso_date(wrapper):
    # LLPs come back with snake_case keys and an ISO date; this shape crashed
    # the old service (ticket #5823).
    r = wrapper.post("/v1/validate", json={"registration_number": "33DNBR2017LL219"}, headers=ORG)
    body = assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert body["data"]["entity_name"] == "QUORVIN TEXTILES LLP"
    assert body["data"]["incorporated_on"] == "2017-03-17"
    assert body["data"]["registration_number_masked"] == "33**********219"


def test_no_match_is_billed(wrapper):
    r = wrapper.post("/v1/validate", json={"registration_number": "33TNBY2011PC310"}, headers=ORG)
    body = assert_envelope(r, http_status=200, error_code="NO_MATCH", billed=True)
    assert body["data"] is None
    assert billing(wrapper)["charges"][0]["error_code"] == "NO_MATCH"


@pytest.mark.parametrize("kwargs", [
    {"json": {"registration_number": "not-a-number"}, "headers": ORG},
    {"json": {"registration_number": "27BRKN2014PC48"}, "headers": ORG},
    {"json": {}, "headers": ORG},
    {"json": {"registration_number": 123}, "headers": ORG},
    {"json": FOUND, "headers": {}},                       # missing X-Org-Id
    {"content": b"not json", "headers": {**ORG, "Content-Type": "application/json"}},
    {"content": b"", "headers": ORG},                     # missing body
    {"json": ["a", "list"], "headers": ORG},
])
def test_malformed_requests_are_envelope_400_and_not_billed(wrapper, provider, kwargs):
    r = wrapper.post("/v1/validate", **kwargs)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert billing(wrapper)["total"] == "0.00"
    assert provider.get("/_usage").json()["billable_calls"] == 0


def test_provider_rejected_number_is_400(wrapper):
    # Well formed for our regex, but the provider rejects the 00 state code.
    r = wrapper.post("/v1/validate", json={"registration_number": "00BRKN2014PC481"}, headers=ORG)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    assert billing(wrapper)["total"] == "0.00"


def test_trim_and_uppercase_before_lookup(wrapper):
    r = wrapper.post("/v1/validate", json={"registration_number": " 27brkn2014pc481 "}, headers=ORG)
    assert_envelope(r, http_status=200, error_code=None, billed=True)


def test_replay_same_submission_not_charged_again(wrapper, provider):
    headers = {**ORG, "X-Submission-Id": "s-9"}
    first = wrapper.post("/v1/validate", json=FOUND, headers=headers)
    second = wrapper.post("/v1/validate", json=FOUND, headers=headers)
    assert_envelope(first, http_status=200, error_code=None, billed=True)
    body = assert_envelope(second, http_status=200, error_code=None, billed=False, replayed=True)
    assert body["data"] == first.json()["data"]
    assert len(billing(wrapper)["charges"]) == 1
    assert provider.get("/_usage").json()["billable_calls"] == 1


def test_replay_compares_reg_after_normalisation(wrapper):
    headers = {**ORG, "X-Submission-Id": "s-10"}
    wrapper.post("/v1/validate", json=FOUND, headers=headers)
    r = wrapper.post("/v1/validate",
                     json={"registration_number": " 27brkn2014pc481 ", "purpose": "vendor onboarding"},
                     headers=headers)
    assert_envelope(r, http_status=200, error_code=None, billed=False, replayed=True)


def test_same_submission_different_body_conflicts(wrapper):
    headers = {**ORG, "X-Submission-Id": "s-11"}
    wrapper.post("/v1/validate", json=FOUND, headers=headers)
    for changed in ({"registration_number": "29QLMR2017LL236", "purpose": "vendor onboarding"},
                    {"registration_number": "27BRKN2014PC481", "purpose": "something else"}):
        r = wrapper.post("/v1/validate", json=changed, headers=headers)
        assert_envelope(r, http_status=409, error_code="SUBMISSION_CONFLICT", billed=False)
    assert len(billing(wrapper)["charges"]) == 1


def test_validation_runs_before_submission_lookup(wrapper):
    headers = {**ORG, "X-Submission-Id": "s-12"}
    wrapper.post("/v1/validate", json=FOUND, headers=headers)
    r = wrapper.post("/v1/validate", json={"registration_number": "bad"}, headers=headers)
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)


def test_submission_ids_are_scoped_per_org(wrapper, provider):
    headers = {"X-Submission-Id": "shared-id"}
    a = wrapper.post("/v1/validate", json=FOUND, headers={**headers, "X-Org-Id": "org_a"})
    b = wrapper.post("/v1/validate", json=FOUND, headers={**headers, "X-Org-Id": "org_b"})
    assert_envelope(a, http_status=200, error_code=None, billed=True)
    assert_envelope(b, http_status=200, error_code=None, billed=True)
    assert billing(wrapper, "org_a")["total"] == billing(wrapper, "org_b")["total"] == "6.00"
    # Provider dedupe keys are account-scoped, so each org must get its own:
    # two billable provider lookups, not one shared cached answer.
    assert provider.get("/_usage").json()["billable_calls"] == 2


def test_errors_are_not_remembered(wrapper, provider):
    headers = {**ORG, "X-Submission-Id": "s-13"}
    provider.post("/_mode/outage")
    r = wrapper.post("/v1/validate", json=FOUND, headers=headers)
    assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    provider.post("/_mode/normal")
    r = wrapper.post("/v1/validate", json=FOUND, headers=headers)
    assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert len(billing(wrapper)["charges"]) == 1


def test_throttled_is_429_not_billed_and_not_retried(wrapper, provider):
    provider.post("/_mode/ratelimit")
    r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=429, error_code="REGISTRY_THROTTLED", billed=False)
    assert billing(wrapper)["total"] == "0.00"
    # The provider bills throttled requests, so we must not retry internally.
    assert provider.get("/_usage").json()["billable_calls"] == 1


def test_provider_failure_rows(wrapper, provider):
    provider.post("/_mode/malformed")
    r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    # E214: register could not serve this entity.
    provider.post("/_mode/normal")
    r = wrapper.post("/v1/validate", json={"registration_number": "24VRDL2019PC777"}, headers=ORG)
    assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    assert billing(wrapper)["total"] == "0.00"


def test_billing_requires_org_and_is_plain_json(wrapper):
    r = wrapper.get("/v1/billing")
    assert_envelope(r, http_status=400, error_code="MALFORMED_REQUEST", billed=False)
    wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    wrapper.post("/v1/validate", json={"registration_number": "33TNBY2011PC310"}, headers=ORG)
    body = billing(wrapper)
    assert body["total"] == "12.00"
    assert [c["amount"] for c in body["charges"]] == ["6.00", "6.00"]
    assert body["charges"][0]["submission_id"] is None


def test_purpose_is_never_sent_to_provider_or_returned(wrapper, monkeypatch):
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        seen["call_id"] = request.headers.get("x-call-id")
        return httpx.Response(200, json={
            "state": "DONE",
            "entity": {"EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                       "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"}})

    monkeypatch.setattr(wrapper_app, "http",
                        httpx.Client(transport=httpx.MockTransport(handler),
                                     base_url="http://provider"))
    r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert seen["body"] == {"brn": "27BRKN2014PC481"}
    assert seen["call_id"]
    assert "vendor onboarding" not in r.text


def test_logs_never_contain_registration_number(wrapper, caplog):
    with caplog.at_level(logging.INFO):
        wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert "27BRKN2014PC481" not in caplog.text
    assert "vendor onboarding" not in caplog.text


# --- Part 4: reliability -------------------------------------------------

def test_timeout_is_504_not_billed_and_not_retried(wrapper, monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ReadTimeout("slow", request=request)

    monkeypatch.setattr(wrapper_app, "http",
                        httpx.Client(transport=httpx.MockTransport(handler),
                                     base_url="http://provider"))
    r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=504, error_code="REGISTRY_TIMEOUT", billed=False)
    assert billing(wrapper)["total"] == "0.00"
    # After a timeout the provider may or may not have billed us and has not
    # stored the dedupe key, so retrying could double-bill: exactly one call.
    assert len(calls) == 1


def test_flaky_5xx_is_retried_with_same_call_id(wrapper, monkeypatch):
    call_ids = []
    attempts = {"n": 0}

    def handler(request):
        attempts["n"] += 1
        call_ids.append(request.headers.get("x-call-id"))
        if attempts["n"] < 3:
            return httpx.Response(502, json={"error": "bad gateway"})
        return httpx.Response(200, json={
            "state": "DONE",
            "entity": {"EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                       "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"}})

    monkeypatch.setattr(wrapper_app, "http",
                        httpx.Client(transport=httpx.MockTransport(handler),
                                     base_url="http://provider"))
    r = wrapper.post("/v1/validate", json=FOUND, headers={**ORG, "X-Submission-Id": "s-20"})
    assert_envelope(r, http_status=200, error_code=None, billed=True)
    assert attempts["n"] == 3
    assert len(set(call_ids)) == 1  # same dedupe key: provider cannot bill twice
    assert len(billing(wrapper)["charges"]) == 1


def test_circuit_breaker_fails_fast_when_provider_down(wrapper, provider):
    provider.post("/_mode/outage")
    for _ in range(2):
        r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
        assert_envelope(r, http_status=502, error_code="REGISTRY_FAILURE", billed=False)
    # Breaker is open now: fail fast without calling the provider.
    r = wrapper.post("/v1/validate", json=FOUND, headers=ORG)
    assert_envelope(r, http_status=503, error_code="REGISTRY_DOWN", billed=False)
    assert billing(wrapper)["total"] == "0.00"


def test_inflight_same_submission_waits_and_replays(wrapper, monkeypatch):
    def handler(request):
        time.sleep(0.5)
        return httpx.Response(200, json={
            "state": "DONE",
            "entity": {"EntityName": "QUORVIN TEXTILES PRIVATE LIMITED",
                       "IncorpDate": "17/03/2014", "EntityStatus": "LIVE"}})

    monkeypatch.setattr(wrapper_app, "http",
                        httpx.Client(transport=httpx.MockTransport(handler),
                                     base_url="http://provider"))
    headers = {**ORG, "X-Submission-Id": "s-21"}
    results = {}

    def call(name):
        with TestClient(wrapper_app.app, raise_server_exceptions=False) as client:
            results[name] = client.post("/v1/validate", json=FOUND, headers=headers)

    threads = [threading.Thread(target=call, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    billed = sorted(r.json()["billed"] for r in results.values())
    assert billed == [False, True]  # one charge in total
    assert len(billing(wrapper)["charges"]) == 1
