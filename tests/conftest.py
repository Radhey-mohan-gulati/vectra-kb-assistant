"""Offline test helpers: no network, no keys.

FakeEmbedder turns text into a bag-of-words vector, so similar words give
similar vectors. FakeLLM records what it was sent and returns a canned reply
(or raises, to simulate a broken reply).
"""

import hashlib
import math
import re

import pytest

from app.agent import Agent
from app.config import ROOT, Settings
from app.ingest import run_ingest
from app.rag import Assistant
from app.tickets import TicketStore
from app.vector_store import LocalStore

DIM = 512
STOP = {
    "a", "an", "the", "is", "are", "to", "of", "in", "on", "for", "and", "or", "my", "i", "it",
    "how", "do", "does", "what", "with", "by", "from", "at", "be", "you", "your", "can", "this",
}  # fmt: skip


class FakeEmbedder:
    def __init__(self):
        self.calls = 0

    def embed(self, texts, kind="passage"):
        self.calls += 1
        out = []
        for t in texts:
            v = [0.0] * DIM
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                if w not in STOP:
                    v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out


class FakeLLM:
    """Cites the first article it was given, unless a reply (or an exception) is forced.
    pick_tool returns `tool` (or raises it), so the agent can be tested without a real AI."""

    def __init__(self, reply=None, tool=("search_knowledge_base", {})):
        self.reply = reply
        self.tool = tool
        self.calls = []
        self.tool_calls = []

    def generate(self, system_prompt, user_prompt):
        self.calls.append(user_prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        if self.reply is not None:
            return self.reply
        doc = re.search(r'doc_id="([^"]+)"', user_prompt).group(1)
        return {"answer": f"Answer based on {doc}.", "citations": [doc], "abstained": False}

    def pick_tool(self, messages, tools, force=None):
        self.tool_calls.append({"messages": messages, "force": force})
        if isinstance(self.tool, Exception):
            raise self.tool
        return self.tool


@pytest.fixture
def settings(tmp_path):
    return Settings(
        _env_file=None,
        groq_api_key="",
        pinecone_api_key="",
        vector_store="local",
        local_index_path=str(tmp_path / "index.json"),
        kb_dir=str(ROOT / "kb"),
        allowed_statuses="current",
        top_k=5,
        min_score=0.15,
        escalation_doc_id="KB-003",
        app_api_key="",
        database_path=":memory:",
    )


@pytest.fixture
def store(settings):
    s = LocalStore(settings.path(settings.local_index_path))
    run_ingest(settings, s, FakeEmbedder())
    return s


def make_assistant(settings, store, llm=None, embedder=None):
    return Assistant(settings, store, embedder or FakeEmbedder(), llm or FakeLLM())


def make_agent(settings, store, llm=None):
    return Agent(settings, make_assistant(settings, store, llm), TicketStore(":memory:"))
