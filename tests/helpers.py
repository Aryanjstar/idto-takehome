ENVELOPE_KEYS = {"status", "error_code", "message", "data", "billed"}


def assert_envelope(response, *, http_status: int, error_code, billed: bool, replayed: bool = False) -> dict:
    assert response.status_code == http_status, response.text
    body = response.json()
    assert set(body) == ENVELOPE_KEYS | ({"replayed"} if replayed else set()), body
    assert body["error_code"] == error_code, body
    assert body["billed"] is billed, body
    if replayed:
        assert body["replayed"] is True and body["status"] == "success" and not body["billed"], body
    else:
        assert body["billed"] is (body["status"] == "success"), body
    return body
