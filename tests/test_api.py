"""Step 5: the HTTP API (offline, fake AI)."""

import pytest
from fastapi.testclient import TestClient

import app.api as api
from tests.conftest import make_assistant


@pytest.fixture
def client(settings, store, monkeypatch):
    assistant = make_assistant(settings, store)
    api.app.dependency_overrides[api.assistant_dep] = lambda: assistant
    monkeypatch.setattr(api, "get_settings", lambda: settings)
    yield TestClient(api.app)  # not a context manager: startup warm-up (real OpenAI) is skipped
    api.app.dependency_overrides.clear()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["vector_store"] == "local" and body["vectors"] == 13


def test_answer_shape(client):
    r = client.post("/answer", json={"question": "What is the P2 ticket priority resolution SLA?"})
    assert r.status_code == 200
    body = r.json()
    assert {"answer", "citations", "abstained", "meta"} <= set(body)
    assert isinstance(body["meta"]["sources"], list)


def test_request_id_is_the_same_in_header_body_and_logs(client):
    r = client.post("/answer", json={"question": "account locked"}, headers={"X-Request-ID": "abc123"})
    assert r.headers["X-Request-ID"] == "abc123"
    assert r.json()["meta"]["request_id"] == "abc123"


def test_empty_and_too_long_questions_rejected(client):
    assert client.post("/answer", json={"question": ""}).status_code == 422
    assert client.post("/answer", json={"question": "x" * 5000}).status_code == 422


def test_api_key_enforced_when_set(client, settings, monkeypatch):
    locked = settings.model_copy(update={"app_api_key": "test-key"})
    monkeypatch.setattr(api, "get_settings", lambda: locked)
    q = {"question": "account locked"}
    assert client.post("/answer", json=q).status_code == 401
    assert client.post("/answer", json=q, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/answer", json=q, headers={"X-API-Key": "test-key"}).status_code == 200


def test_page_and_assets_are_served(client):
    assert "Vectra" in client.get("/").text
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200
