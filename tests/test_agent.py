"""The agent: tool choice, ticket drafts, and who can see what (offline, fake AI)."""

from app.config import ROOT
from app.llm import LLMUnavailableError
from app.tickets import TicketStore, priority_policy, sla_for
from tests.conftest import FakeLLM, make_agent

ME, OTHER = "visitor-me-1", "visitor-other-2"
LOCKED = "How do I reset my password? Account locked after failed sign-in attempts"
DRAFT = ("draft_ticket", {"title": "Keyboard broken", "category": "Hardware", "priority": "P3",
                          "description": "Keyboard stopped working."})  # fmt: skip


# ---------- choosing ----------
def test_question_goes_to_the_knowledge_base(settings, store):
    r = make_agent(settings, store).handle(LOCKED, visitor=ME)
    assert r.tool == "search_knowledge_base" and r.chosen_by == "ai"
    assert r.result.citations == ["KB-001"]


def test_first_question_is_searched_in_the_users_own_words(settings, store):
    llm = FakeLLM(tool=("search_knowledge_base", {"question": "something the AI made up"}))
    r = make_agent(settings, store, llm).handle(LOCKED, visitor=ME)
    assert r.searched_for == "" and LOCKED in llm.calls[0]


def test_follow_up_uses_the_completed_question(settings, store):
    llm = FakeLLM(tool=("search_knowledge_base", {"question": "Does ZenTunnel VPN work on macOS?"}))
    history = [{"role": "user", "text": "ZenTunnel VPN help"}, {"role": "assistant", "text": "Sure."}]
    r = make_agent(settings, store, llm).handle("does it work on mac?", history, visitor=ME)
    assert r.searched_for == "Does ZenTunnel VPN work on macOS?"
    assert "Does ZenTunnel VPN work on macOS?" in llm.calls[0]


def test_ai_down_still_answers_questions(settings, store):
    llm = FakeLLM(tool=LLMUnavailableError("limit"))
    r = make_agent(settings, store, llm).handle(LOCKED, visitor=ME)
    assert r.tool == "search_knowledge_base" and r.chosen_by == "fallback" and not r.result.abstained


def test_ai_down_keeps_the_context_of_a_short_follow_up(settings, store):
    llm = FakeLLM(tool=LLMUnavailableError("limit"))
    history = [
        {"role": "user", "text": "ZenTunnel VPN server address"},
        {"role": "assistant", "text": "zt-gw"},
    ]
    r = make_agent(settings, store, llm).handle("does it work on linux too?", history, visitor=ME)
    assert r.searched_for == "ZenTunnel VPN server address does it work on linux too?"
    assert "KB-007" in llm.calls[0]


def test_a_question_is_looked_up_before_any_ticket(settings, store):
    llm = FakeLLM(tool=DRAFT)  # the AI wants a ticket, but nobody asked for one
    history = [{"role": "user", "text": "My chair broke"}, {"role": "assistant", "text": "Raise a ticket?"}]
    question = "Where do I sign up for a parking pass at the Gurugram office?"
    r = make_agent(settings, store, llm).handle(question, history, visitor=ME)
    assert r.tool == "search_knowledge_base" and r.chosen_by == "rule" and r.draft is None


def test_ticket_requests_and_yes_are_respected(settings, store):
    agent = make_agent(settings, store, FakeLLM(tool=DRAFT))
    history = [{"role": "user", "text": "My chair broke"}, {"role": "assistant", "text": "Raise a ticket?"}]
    for message in ("Mera mouse kharab hai, ticket bana do", "I need an engineer", "please log this"):
        assert agent.handle(message, visitor=ME).tool == "draft_ticket", message
    for message in ("yes please", "ok do it", "haan"):
        assert agent.handle(message, history, visitor=ME).tool == "draft_ticket", message


def test_unknown_tool_falls_back_to_search(settings, store):
    r = make_agent(settings, store, FakeLLM(tool=("delete_all_tickets", {}))).handle(LOCKED, visitor=ME)
    assert r.tool == "search_knowledge_base" and r.chosen_by == "fallback"


def test_repeated_question_costs_no_ai_call(settings, store):
    llm = FakeLLM()
    agent = make_agent(settings, store, llm)
    agent.handle(LOCKED, visitor=ME)
    r = agent.handle(LOCKED, visitor=OTHER)
    assert r.result.cached and len(llm.tool_calls) == 1 and len(llm.calls) == 1


# ---------- drafting: the AI never saves anything ----------
def test_draft_is_not_saved(settings, store):
    agent = make_agent(settings, store, FakeLLM(tool=DRAFT))
    before = len(agent.tickets.visible(ME))
    r = agent.handle("raise a ticket for my keyboard", visitor=ME)
    assert r.tool == "draft_ticket" and r.draft["title"] == "Keyboard broken"
    assert r.sla["P1"]["resolution"] == "4 hours"
    assert len(agent.tickets.visible(ME)) == before


def test_bad_draft_values_are_corrected(settings, store):
    bad = {"title": "x" * 300, "category": "Pizza", "priority": "P0", "description": None}
    r = make_agent(settings, store, FakeLLM(tool=("draft_ticket", bad))).handle("open a ticket", visitor=ME)
    assert len(r.draft["title"]) == 80
    assert (r.draft["category"], r.draft["priority"]) == ("Other", "P3")
    assert r.draft["description"] == "open a ticket"


def test_draft_button_forces_the_tool_and_survives_ai_down(settings, store):
    llm = FakeLLM(tool=LLMUnavailableError("limit"))
    history = [
        {"role": "user", "text": "How do I reset my password?"},
        {"role": "assistant", "text": "Use the reset page."},
        {"role": "user", "text": "My chair is broken"},
        {"role": "assistant", "text": "Not covered."},
    ]
    r = make_agent(settings, store, llm).handle("Draft a ticket", history, visitor=ME, want_ticket=True)
    assert llm.tool_calls[0]["force"] == "draft_ticket"
    assert r.tool == "draft_ticket" and r.draft["title"] == "My chair is broken"


def test_personal_data_never_reaches_the_agent_model(settings, store):
    llm = FakeLLM(tool=DRAFT)
    history = [{"role": "user", "text": "I'm Anand Sharma, call me on +91 9876543210"}]
    r = make_agent(settings, store, llm).handle("mail a@b.com and raise a ticket", history, visitor=ME)
    sent = str(llm.tool_calls)
    for secret in ("Anand", "9876543210", "a@b.com"):
        assert secret not in sent
    assert r.pii_masked == ["email"]


# ---------- checking: only your own tickets ----------
def test_ticket_number_is_looked_up_without_ai(settings, store):
    llm = FakeLLM()
    r = make_agent(settings, store, llm).handle("any news on vl-1001?", visitor=ME)
    assert r.tool == "check_ticket" and r.ticket["id"] == "VL-1001" and llm.tool_calls == []


def test_other_visitors_tickets_and_questions_stay_private(settings, store):
    agent = make_agent(settings, store)
    mine = agent.tickets.create(ME, "My secret issue", "Other", "P3", "details")
    assert agent.handle(f"status of {mine['id']}", visitor=ME).ticket["title"] == "My secret issue"
    r = agent.handle(f"status of {mine['id']}", visitor=OTHER)
    assert r.ticket is None and "secret" not in r.message
    assert all(t["sample"] for t in agent.tickets.visible(OTHER))
    agent.handle("zebra giraffe banana smoothie recipe", visitor=ME)
    assert any(not g["sample"] for g in agent.tickets.gaps(ME))
    assert all(g["sample"] for g in agent.tickets.gaps(OTHER))


# ---------- gaps + SLA ----------
def test_unanswered_questions_are_counted(settings, store):
    agent = make_agent(settings, store)
    for _ in range(2):
        agent.handle("zebra giraffe banana smoothie recipe", visitor=ME)
    assert agent.tickets.gaps(ME)[0] == {
        "question": "zebra giraffe banana smoothie recipe", "asked": 2, "sample": False,
    }  # fmt: skip


def test_ai_limit_is_not_listed_as_a_gap(settings, store):
    s = settings.model_copy(update={"quote_min_score": 0.99})
    agent = make_agent(s, store, FakeLLM(LLMUnavailableError("limit")))
    agent.handle(LOCKED, visitor=ME)
    assert all(g["sample"] for g in agent.tickets.gaps(ME))


def test_sla_comes_from_the_kb_table():
    policy = priority_policy(ROOT / "kb", "KB-003")
    p1 = sla_for("P1", policy)
    assert (p1["first_response"], p1["resolution"]) == ("15 minutes", "4 hours")
    assert "4357" in p1["note"]
    assert sla_for("P4", policy)["resolution"] == "5 business days" and not sla_for("P4", policy)["note"]
    assert sla_for("P9", policy) == {}


def test_samples_are_added_only_once(tmp_path):
    path = str(tmp_path / "t.db")
    first = TicketStore(path)
    first.create(ME, "Kept after a restart", "Other", "P3", "details")
    again = TicketStore(path)
    assert again.visible(ME)[0]["title"] == "Kept after a restart"
    assert len(again.visible(ME)) == len(first.visible(ME))
