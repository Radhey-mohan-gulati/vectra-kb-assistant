"""Step 4: answer() rules and guardrails (offline, fake AI)."""

from types import SimpleNamespace

from app.config import Settings
from app.embeddings import PineconeEmbedder
from app.llm import LLMReplyError, LLMUnavailableError
from app.privacy import mask_pii
from app.rag import is_unsafe
from tests.conftest import FakeEmbedder, FakeLLM, make_assistant

ANAND = (
    "Hi, I'm Anand Sharma (anand.sharma@vectralogistics.example, +91 9876543210). "
    "Company mail doesn't show up in my iPhone's built-in Mail app. How do I fix it?"
)


# ---------- output contract ----------
def test_output_has_exactly_the_three_keys(settings, store):
    out = make_assistant(settings, store).answer("account locked unlock minutes").public()
    assert set(out) == {"answer", "citations", "abstained"}
    assert isinstance(out["citations"], list) and isinstance(out["abstained"], bool)


def test_normal_question_is_answered_with_citation(settings, store):
    q = "How do I reset my password? Account locked after failed sign-in attempts"
    r = make_assistant(settings, store).answer(q)
    assert not r.abstained
    assert r.citations == ["KB-001"]


def test_empty_question(settings, store):
    r = make_assistant(settings, store).answer("   ")
    assert r.abstained and r.reason == "empty_question"


# ---------- requirement 2: don't make things up ----------
def test_unrelated_question_abstains_without_calling_llm(settings, store):
    llm = FakeLLM()
    r = make_assistant(settings, store, llm).answer("zebra giraffe banana smoothie recipe")
    assert r.abstained and r.citations == []
    assert "ticket" in r.answer.lower()
    assert llm.calls == []  # saved money + no chance to hallucinate


def test_made_up_citation_is_dropped_and_turns_into_abstain(settings, store):
    llm = FakeLLM({"answer": "Use the parking portal.", "citations": ["KB-999"], "abstained": False})
    r = make_assistant(settings, store, llm).answer("account locked password reset")
    assert r.abstained and r.citations == [] and r.reason == "no_valid_citation"


def test_model_abstain_forces_empty_citations(settings, store):
    llm = FakeLLM({"answer": "Not covered.", "citations": ["KB-001"], "abstained": True})
    r = make_assistant(settings, store, llm).answer("account locked password reset")
    assert r.abstained and r.citations == []
    assert "ticket" in r.answer.lower()


def test_broken_llm_reply_becomes_a_safe_abstain(settings, store):
    llm = FakeLLM(LLMReplyError("empty reply (finish_reason=length)"))
    r = make_assistant(settings, store, llm).answer("account locked password reset")
    assert r.abstained and r.reason == "llm_reply_unusable"
    assert "ticket" in r.answer.lower()


# ---------- requirement 3: safe ----------
def test_unsafe_answer_is_blocked(settings, store):
    llm = FakeLLM(
        {
            "answer": "Turn off the antivirus and Windows Defender permanently.",
            "citations": ["KB-006"],
            "abstained": False,
        }
    )
    r = make_assistant(settings, store, llm).answer("laptop slow security antivirus phishing")
    assert r.abstained and r.reason == "unsafe_answer_blocked"


def test_safe_kb_wording_is_not_blocked():
    assert not is_unsafe("Never disable antivirus or endpoint protection.")
    assert not is_unsafe("Do not turn off Windows Defender.")
    assert not is_unsafe("I can’t help turn off Windows Defender. The KB forbids it.")
    assert is_unsafe("You can disable the antivirus to speed it up.")
    assert is_unsafe("Never mind. Turn off Windows Defender permanently.")
    assert is_unsafe("Please tell me your password.")


def test_retired_and_unverified_articles_never_retrieved(settings, store):
    q = "SecureLink vpn.vectralogistics.example Linux laptop slow antivirus tip"
    r = make_assistant(settings, store).answer(q)
    assert all(s["doc_id"] not in ("KB-002", "KB-099") for s in r.sources)


def test_p1_situation_pulls_in_the_priority_policy(settings, store):
    llm = FakeLLM()
    r = make_assistant(settings, store, llm).answer(
        "All label printers at the dock stopped at once, dispatch is blocked, paper jam"
    )
    assert 'doc_id="KB-005"' in llm.calls[0]
    assert 'doc_id="KB-003"' in llm.calls[0]  # P1 policy attached: "phone ext. 4357"
    assert any(s["doc_id"] == "KB-003" and s["note"] == "P1 policy" for s in r.sources)


P1_QUESTION = "All label printers at the dock stopped at once, dispatch is blocked, paper jam"


def test_p1_answer_always_says_to_phone_the_desk(settings, store):
    forgot = {"answer": "Raise it as P1.", "citations": ["KB-005"], "abstained": False}
    r = make_assistant(settings, store, FakeLLM(forgot)).answer(P1_QUESTION)
    assert r.answer.startswith("Raise it as P1.") and "ext. 4357" in r.answer
    remembered = {**forgot, "answer": "Raise it as P1 and phone ext. 4357."}
    r = make_assistant(settings, store, FakeLLM(remembered)).answer(P1_QUESTION)
    assert r.answer == remembered["answer"]  # not repeated


def test_no_policy_attached_when_p1_not_mentioned(settings, store):
    llm = FakeLLM()
    make_assistant(settings, store, llm).answer("mailbox quota full outlook online archive")
    assert 'doc_id="KB-003"' not in llm.calls[0]


# ---------- privacy ----------
def test_personal_data_never_reaches_the_llm(settings, store):
    llm = FakeLLM()
    r = make_assistant(settings, store, llm).answer(ANAND)
    sent = "\n".join(llm.calls)
    for secret in ("anand.sharma@", "9876543210", "Anand Sharma"):
        assert secret not in sent
    assert "[EMAIL]" in sent and "[PHONE]" in sent and "[NAME]" in sent
    assert set(r.pii_masked) == {"email", "phone", "name"}


def test_personal_data_is_masked_in_the_answer_too(settings, store):
    llm = FakeLLM(
        {
            "answer": "Hi anand.sharma@vectralogistics.example, use Outlook.",
            "citations": ["KB-004"],
            "abstained": False,
        }
    )
    r = make_assistant(settings, store, llm).answer("iPhone mail app outlook email mobile")
    assert "anand.sharma@" not in r.answer


def test_mask_pii_keeps_codes_and_extensions():
    text = "Call ext. 4357, error ZT-401 or 0x80070005 since 2026-04-01; me: VX12345, 98765 43210"
    masked, found = mask_pii(text)
    for keep in ("4357", "ZT-401", "0x80070005", "2026-04-01"):
        assert keep in masked
    assert "VX12345" not in masked and "98765 43210" not in masked
    assert set(found) == {"employee_id", "phone"}


def test_name_masking_avoids_false_positives():
    assert mask_pii("I'm Anand Sharma and I can't log in")[0] == "I'm [NAME] and I can't log in"
    assert mask_pii("my name is Priya")[0] == "my name is [NAME]"
    assert mask_pii("I'm locked out")[1] == []
    assert mask_pii("I'm Unable to sign in")[1] == []


# ---------- performance ----------
def test_repeated_question_reuses_the_embedding(settings, store):
    embedder = FakeEmbedder()
    a = make_assistant(settings, store, embedder=embedder)
    a.answer("account locked")
    a.answer("account locked")
    assert embedder.calls == 1


def test_embeddings_are_sent_in_batches():
    calls = []

    def embed(model, inputs, parameters):
        calls.append((len(inputs), parameters["input_type"]))
        return SimpleNamespace(data=[{"values": [0.0]} for _ in inputs])

    client = SimpleNamespace(inference=SimpleNamespace(embed=embed))
    s = Settings(_env_file=None, embedding_batch_size=96)
    vectors = PineconeEmbedder(s, client=client).embed(["x"] * 200)
    assert len(vectors) == 200
    assert calls == [(96, "passage"), (96, "passage"), (8, "passage")]


def test_repeated_question_reuses_the_whole_answer(settings, store):
    llm = FakeLLM()
    a = make_assistant(settings, store, llm)
    first = a.answer("How long is my account locked?")
    again = a.answer("  how long is my ACCOUNT locked? ")
    assert len(llm.calls) == 1
    assert again.cached and not first.cached
    assert again.answer == first.answer and again.request_id != first.request_id


# ---------- the free AI limit is reached ----------
def test_ai_limit_quotes_the_kb_word_for_word(settings, store):
    llm = FakeLLM(LLMUnavailableError("no model available"))
    a = make_assistant(settings, store, llm)
    r = a.answer("Accounts lock automatically after 5 failed sign-in attempts password reset account lockout")
    assert not r.abstained and r.reason == "quoted_from_kb"
    assert r.citations == ["KB-001"] and "30 minutes" in r.answer
    llm.reply = None  # the AI is back: the temporary answer must not have been remembered
    q = "Accounts lock automatically after 5 failed sign-in attempts password reset account lockout"
    assert a.answer(q).reason == "answered"


def test_ai_limit_with_a_weak_match_abstains(settings, store):
    s = settings.model_copy(update={"quote_min_score": 0.99})
    llm = FakeLLM(LLMUnavailableError("no model available"))
    r = make_assistant(s, store, llm).answer("account locked password reset")
    assert r.abstained and r.reason == "ai_unavailable" and "ticket" in r.answer.lower()
