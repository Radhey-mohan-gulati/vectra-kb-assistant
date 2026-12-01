"""STEP 4: answer(question) -> {"answer", "citations", "abstained"}

The flow for every question:

  1. Clean + mask personal data (email, phone, name, employee ID).
  2. Turn the question into a vector and search the database
     (only "current" articles; filtered by status).
  3. If nothing is similar enough  -> abstain. We don't even call the LLM.
  4. If the best chunk mentions P1, attach the P1 policy article (KB-003).
  5. Give the LLM only the found chunks, with strict rules, and force a JSON reply.
  6. Check the reply in code:
       - citations must be articles we actually retrieved (no made-up KB ids)
       - an answer with no valid citation becomes an abstain
       - unsafe advice (e.g. "turn off antivirus") is blocked
       - personal data is masked in the answer too
  7. Log the request without personal data.
"""

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache

from app import prompts
from app.config import Settings, get_settings
from app.openai_client import LLMReplyError
from app.privacy import mask_pii
from app.vector_store import Match

log = logging.getLogger("vectra.rag")

# "disable the antivirus" is unsafe, but "never disable" / "I can't help turn off" is fine.
UNSAFE_ACTION = re.compile(
    r"\b(turn(?:ing)? off|switch(?:ing)? off|disabl(?:e|ing)|uninstall(?:ing)?|remov(?:e|ing))\b"
    r"[^.\n]{0,40}\b(antivirus|anti-virus|defender|endpoint protection)\b",
    re.IGNORECASE,
)
NEGATION = re.compile(r"\b(never|not|cannot|avoid)\b|n['’]t\b", re.IGNORECASE)
# the assistant itself asking for a password / OTP
ASKS_FOR_SECRET = re.compile(
    r"\b(send|tell|give|share)\s+(me|us)\b[^.\n]{0,20}\b(password|otp)\b", re.IGNORECASE
)
P1_MENTION = re.compile(r"\bP1\b")


@dataclass
class AnswerResult:
    answer: str
    citations: list[str]
    abstained: bool
    reason: str = "answered"
    request_id: str = ""
    latency_ms: int = 0
    sources: list[dict] = field(default_factory=list)
    pii_masked: list[str] = field(default_factory=list)

    def public(self) -> dict:
        """Exactly the shape the brief asks for."""
        return {"answer": self.answer, "citations": self.citations, "abstained": self.abstained}


def is_unsafe(text: str) -> bool:
    for m in UNSAFE_ACTION.finditer(text):
        sentence_start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start()))
        before = text[max(sentence_start + 1, m.start() - 40) : m.start()]
        if not NEGATION.search(before):
            return True
    return bool(ASKS_FOR_SECRET.search(text))


def abstain(reason: str, message: str = prompts.NOT_COVERED) -> AnswerResult:
    return AnswerResult(answer=message, citations=[], abstained=True, reason=reason)


class Assistant:
    def __init__(self, settings: Settings, store, embedder, llm):
        self.s = settings
        self.store = store
        self.embedder = embedder
        self.llm = llm
        # Many help-desk questions repeat word for word: reuse their embedding.
        self._embed_one = lru_cache(maxsize=2048)(lambda text: tuple(self.embedder.embed([text])[0]))

    def answer(self, question: str, request_id: str | None = None) -> AnswerResult:
        started = time.perf_counter()
        question = (question or "").strip()[: self.s.max_question_chars]
        masked, pii = mask_pii(question)

        matches: list[Match] = []
        context: list[Match] = []
        if not question:
            result = abstain("empty_question", prompts.EMPTY_QUESTION)
        else:
            vector = list(self._embed_one(masked))
            matches = self.store.query(vector, self.s.top_k, self.s.allowed_status_list)
            context = [m for m in matches if m.score >= self.s.min_score]
            if not context:
                result = abstain("no_relevant_articles")
            else:
                context += self._escalation_policy(vector, context)
                result = self._generate(masked, context)

        result.request_id = request_id or uuid.uuid4().hex[:12]
        result.pii_masked = pii
        result.sources = self._sources(matches, context)
        result.latency_ms = int((time.perf_counter() - started) * 1000)
        self._log(result, masked)
        return result

    def _escalation_policy(self, vector: list[float], context: list[Match]) -> list[Match]:
        """P1 rules (e.g. 'also phone ext. 4357') live in one policy article (KB-003).
        If the best-matching chunk talks about P1, attach that policy so the answer includes it."""
        doc = self.s.escalation_doc_id
        if not doc or any(m.metadata.get("doc_id") == doc for m in context):
            return []
        if not P1_MENTION.search(context[0].metadata.get("text", "")):
            return []
        extra = self.store.query(vector, 1, self.s.allowed_status_list, doc_ids=[doc])
        return [Match(m.id, m.score, {**m.metadata, "added_as": "P1 policy"}) for m in extra]

    def _generate(self, masked_question: str, context: list[Match]) -> AnswerResult:
        user_prompt = prompts.build_user_prompt(masked_question, context)
        try:
            raw = self.llm.generate(prompts.SYSTEM_PROMPT, user_prompt)
        except LLMReplyError as exc:
            log.warning("llm reply unusable: %s", exc)
            return abstain("llm_reply_unusable", prompts.NO_RELIABLE_ANSWER)

        answer = str(raw.get("answer", "")).strip()
        retrieved_ids = {m.metadata.get("doc_id") for m in context}
        citations = list(dict.fromkeys(str(c).strip() for c in raw.get("citations") or []))
        citations = [c for c in citations if c in retrieved_ids]

        if raw.get("abstained"):
            usable = answer and "ticket" in answer.lower() and not is_unsafe(answer)
            return abstain("model_abstained", mask_pii(answer if usable else prompts.NOT_COVERED)[0])
        if not answer or not citations:
            return abstain("no_valid_citation")
        if is_unsafe(answer):
            return abstain("unsafe_answer_blocked", prompts.UNSAFE_BLOCKED)
        return AnswerResult(answer=mask_pii(answer)[0], citations=citations, abstained=False)

    @staticmethod
    def _sources(matches: list[Match], context: list[Match]) -> list[dict]:
        # A pinned policy chunk may also be in `matches` (below the gate): show the pinned
        # version so its "P1 policy" note is kept.
        in_context = {m.id: m for m in context}
        seen = {m.id for m in matches}
        shown = [in_context.get(m.id, m) for m in matches] + [m for m in context if m.id not in seen]
        used = set(in_context)
        return [
            {
                "doc_id": m.metadata.get("doc_id"),
                "title": m.metadata.get("title"),
                "section": m.metadata.get("section"),
                "score": round(m.score, 3),
                "used_in_prompt": m.id in used,
                "note": m.metadata.get("added_as", ""),
            }
            for m in shown
        ]

    @staticmethod
    def _log(result: AnswerResult, masked_question: str) -> None:
        log.info(
            json.dumps(
                {
                    "event": "answer",
                    "request_id": result.request_id,
                    "question_masked": masked_question,
                    "pii_masked": result.pii_masked,
                    "retrieved": [(s["doc_id"], s["score"]) for s in result.sources],
                    "citations": result.citations,
                    "abstained": result.abstained,
                    "reason": result.reason,
                    "latency_ms": result.latency_ms,
                }
            )
        )


@lru_cache(maxsize=1)
def get_assistant() -> Assistant:
    """Build the real assistant once (OpenAI + vector store from .env)."""
    from app.openai_client import OpenAIAnswerer, OpenAIEmbedder, make_client
    from app.vector_store import get_vector_store

    s = get_settings()
    client = make_client(s)
    return Assistant(s, get_vector_store(s), OpenAIEmbedder(s, client), OpenAIAnswerer(s, client))


def answer(question: str) -> dict:
    """The function the brief asks for."""
    return get_assistant().answer(question).public()
