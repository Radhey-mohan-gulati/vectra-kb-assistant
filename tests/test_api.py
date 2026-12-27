"""Step 5: the HTTP API (offline, fake AI)."""

import pytest
from fastapi.testclient import TestClient

from app.api import app, get_agent
from app.config import get_settings
from app.rag import get_assistant
from app.security import DailyLimit, get_daily_limit
from tests.conftest import FakeLLM, make_agent


@pytest.fixture
def agent(settings, store):
    return make_agent(settings, store, FakeLLM())


@pytest.fixture
def client(settings, agent):
    limit = DailyLimit()
    app.dependency_overrides = {
        get_settings: lambda: settings,
        get_assistant: lambda: agent.assistant,
        get_agent: lambda: agent,
        get_daily_limit: lambda: limit,
    }
    yield TestClient(app)  # not a context manager: startup warm-up (real AI) is skipped
    app.dependency_overrides = {}


def use(settings, **changes):
    app.dependency_overrides[get_settings] = lambda: settings.model_copy(update=changes)


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["vector_store"] == "local" and body["vectors"] == 13


def test_live_check_needs_nothing_outside(client, agent, monkeypatch):
    monkeypatch.setattr(agent.assistant.store, "count", lambda: 1 / 0)
    assert client.get("/live").json() == {"status": "ok"}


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


def test_api_key_enforced_when_set(client, settings):
    use(settings, app_api_key="test-key")
    q = {"question": "account locked"}
    assert client.post("/answer", json=q).status_code == 401
    assert client.post("/answer", json=q, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/answer", json=q, headers={"X-API-Key": "test-key"}).status_code == 200


def test_page_and_assets_are_served(client):
    assert "Vectra" in client.get("/").text
    assert client.get("/static/js/main.js").status_code == 200
    assert client.get("/static/styles.css").status_code == 200


ME = {"X-Visitor-ID": "visitor-me-1"}
TICKET = {"title": "Keyboard broken", "category": "Hardware", "priority": "P1", "description": "It broke."}


def test_chat_returns_the_tool_and_the_answer(client):
    body = client.post("/chat", json={"message": "account locked password reset"}, headers=ME).json()
    assert body["tool"] == "search_knowledge_base"
    assert body["answer"]["citations"] == ["KB-001"] and body["draft"] is None


def test_create_and_list_tickets(client):
    r = client.post("/tickets", json={**TICKET, "description": "Call me on +91 9876543210"}, headers=ME)
    assert r.status_code == 201
    created = r.json()
    assert "4357" in created["sla"]["note"]  # P1: also phone the desk
    assert "9876543210" not in created["description"]
    assert client.get("/tickets", headers=ME).json()["tickets"][0]["id"] == created["id"]
    others = client.get("/tickets", headers={"X-Visitor-ID": "someone-else"}).json()["tickets"]
    assert created["id"] not in [t["id"] for t in others]
    assert client.get("/gaps", headers=ME).json()["gaps"]


def test_bad_visitor_and_bad_ticket_are_rejected(client):
    assert client.get("/tickets").status_code == 422
    assert client.get("/tickets", headers={"X-Visitor-ID": "sample"}).status_code == 422
    assert client.post("/tickets", json={**TICKET, "priority": "P0"}, headers=ME).status_code == 422


def test_key_protects_every_route_when_set(client, settings):
    use(settings, app_api_key="test-key")
    assert client.post("/chat", json={"message": "hi"}, headers=ME).status_code == 401
    assert client.post("/tickets", json=TICKET, headers=ME).status_code == 401
    assert client.get("/tickets", headers=ME).status_code == 401
    assert client.get("/gaps", headers=ME).status_code == 401
    assert client.get("/tickets", headers={**ME, "X-API-Key": "kéy".encode()}).status_code == 401


# ---------- limits ----------
def test_daily_limit_per_visitor_and_in_total(client, settings):
    ask = lambda: client.post("/answer", json={"question": "account locked"}).status_code  # noqa: E731
    use(settings, daily_messages_per_visitor=2)
    assert [ask() for _ in range(3)] == [200, 200, 429]
    limit = DailyLimit()
    assert [limit.allow(f"address-{i}", per_visitor=5, total=3) for i in range(4)] == [
        True,
        True,
        True,
        False,
    ]


def test_limit_starts_again_the_next_day():
    limit = DailyLimit()
    assert limit.allow("a", 1, 10) and not limit.allow("a", 1, 10)
    limit._day = "2000-01-01"
    assert limit.allow("a", 1, 10)


def test_oversized_and_unsized_requests_are_refused(client):
    big = {"message": "hi", "history": [{"role": "user", "text": "x" * 70_000}]}
    assert client.post("/chat", json=big, headers=ME).status_code == 413
    assert client.post("/chat", content=iter([b"{}"]), headers=ME).status_code == 411


# ---------- security headers, errors, logs ----------
def test_security_headers_on_every_kind_of_response(client):
    for path in ("/", "/static/styles.css", "/health", "/nothing-here"):
        r = client.get(path)
        policy = r.headers["content-security-policy"]
        assert "frame-ancestors 'none'" in policy and "unsafe-inline" not in policy
        assert r.headers["x-content-type-options"] == "nosniff"
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]


def test_page_has_no_inline_code_that_the_policy_would_block(client):
    html = client.get("/").text
    assert "style=" not in html and "onclick" not in html
    assert html.count("<script") == html.count("<script src=") + html.count('<script type="module" src=')


def test_errors_never_leak_details(client, agent, monkeypatch):
    def broken(*_args, **_kwargs):
        raise RuntimeError("secret-host:5432 password=hunter2")

    monkeypatch.setattr(agent.assistant.store, "count", broken)
    monkeypatch.setattr(agent.assistant, "answer", broken)
    for r in (client.get("/health"), client.post("/answer", json={"question": "account locked"})):
        assert r.status_code == 503
        assert "hunter2" not in r.text
        assert r.headers["x-request-id"]


def test_unsafe_request_id_is_replaced(client):
    r = client.get("/health", headers={"X-Request-ID": "bad id\twith spaces"})
    assert " " not in r.headers["X-Request-ID"]
