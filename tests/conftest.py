import pytest


@pytest.fixture(autouse=True)
def disable_background_worker(monkeypatch):
    # The developer's demo .env must not enable real polling in mocked route tests.
    monkeypatch.setenv("ENABLE_NDR_WORKER", "false")
