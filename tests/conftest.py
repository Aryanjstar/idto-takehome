import importlib
import sys

import pytest
from fastapi.testclient import TestClient

sys.dont_write_bytecode = True

from provider import mock_provider
from service import app as service_app


@pytest.fixture
def provider():
    mock_provider.reset_state()
    with TestClient(mock_provider.app, base_url="http://provider") as client:
        yield client


@pytest.fixture
def service(provider, monkeypatch):
    monkeypatch.setattr(service_app, "http", provider)
    monkeypatch.setattr(service_app, "PROVIDER_URL", "http://provider")
    service_app.LEDGER.clear()
    # Reset state added by the Part 3 fix (getattr keeps this fixture working
    # against the original service when capturing the "before" run).
    for name in ("_results", "_inflight"):
        state = getattr(service_app, name, None)
        if state is not None:
            state.clear()
    breaker = getattr(service_app, "_breaker", None)
    if breaker is not None:
        breaker.update(consecutive_failures=0, open_until=0.0)
    return TestClient(service_app.app, raise_server_exceptions=False)


@pytest.fixture
def wrapper(provider, monkeypatch):
    wrapper_app = importlib.reload(importlib.import_module("wrapper.app"))
    monkeypatch.setattr(wrapper_app, "http", provider)
    monkeypatch.setattr(wrapper_app, "PROVIDER_URL", "http://provider")
    return TestClient(wrapper_app.app, raise_server_exceptions=False)
