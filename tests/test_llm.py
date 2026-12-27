"""The Groq wrapper: backup model, limits and broken replies (offline, fake client)."""

import json
from types import SimpleNamespace

import httpx
import pytest
from openai import APIConnectionError, APIStatusError

from app.config import Settings
from app.llm import GroqLLM, LLMReplyError, LLMUnavailableError

S = Settings(_env_file=None, groq_chat_model="big", groq_fast_model="small")
GOOD = {"answer": "ok", "citations": ["KB-001"], "abstained": False}
REQUEST = httpx.Request("POST", "https://api.groq.com")


def http_error(code):
    return APIStatusError("error", response=httpx.Response(code, request=REQUEST), body=None)


def make(outcomes):
    """outcomes: {model: reply text, tool call or exception}. Returns (llm, models tried in order)."""
    tried = []

    def create(model, messages, **kwargs):
        tried.append(model)
        out = outcomes[model]
        if isinstance(out, list):
            out = out.pop(0)
        if isinstance(out, Exception):
            raise out
        message = SimpleNamespace(content=out, tool_calls=None) if isinstance(out, str) else out
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")])

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return GroqLLM(S, client=client), tried


def test_uses_the_large_model_first():
    llm, tried = make({"big": json.dumps(GOOD)})
    assert llm.generate("s", "u") == {**GOOD, "model": "big"}
    assert tried == ["big"]


@pytest.mark.parametrize("problem", [http_error(429), http_error(503), APIConnectionError(request=REQUEST)])
def test_switches_to_the_backup_model(problem):
    llm, tried = make({"big": problem, "small": json.dumps(GOOD)})
    assert llm.generate("s", "u")["model"] == "small"
    assert tried == ["big", "small"]


def test_fancy_characters_become_plain():
    fancy = {**GOOD, "answer": "Use zt\u2011gw.example, quota 50\u202fGB\u200b"}
    llm, _ = make({"big": json.dumps(fancy)})
    assert llm.generate("s", "u")["answer"] == "Use zt-gw.example, quota 50 GB"
    llm, _ = make({"small": call('{"title": "Wi\u2011Fi down"}')})
    assert llm.pick_tool([], [])[1] == {"title": "Wi-Fi down"}


def test_both_models_over_the_limit():
    llm, _ = make({"big": http_error(429), "small": http_error(429)})
    with pytest.raises(LLMUnavailableError):
        llm.generate("s", "u")


def test_wrong_api_key_is_not_hidden():
    llm, _ = make({"big": http_error(401), "small": json.dumps(GOOD)})
    with pytest.raises(APIStatusError):
        llm.generate("s", "u")


def test_broken_reply_raises():
    for reply in ("", "not json"):
        llm, _ = make({"big": reply})
        with pytest.raises(LLMReplyError):
            llm.generate("s", "u")


def call(arguments):
    fn = SimpleNamespace(name="check_ticket", arguments=arguments)
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(function=fn)])


def test_pick_tool_tries_again_after_a_bad_reply():
    llm, tried = make({"small": [http_error(400), call("{}")], "big": call("{}")})
    assert llm.pick_tool([], [])[0] == "check_ticket"
    assert tried == ["small", "small"]


def test_pick_tool_does_not_repeat_a_rate_limited_model():
    llm, tried = make({"small": http_error(429), "big": call("{}")})
    assert llm.pick_tool([], [])[0] == "check_ticket"
    assert tried == ["small", "big"]


def test_pick_tool_reads_the_arguments_and_rejects_bad_ones():
    llm, tried = make({"small": call('{"ticket_id": "VL-1001"}')})
    assert llm.pick_tool([], []) == ("check_ticket", {"ticket_id": "VL-1001"})
    assert tried == ["small"]
    for bad in ("{oops", "[1, 2]"):
        llm, _ = make({"small": call(bad)})
        with pytest.raises(LLMReplyError):
            llm.pick_tool([], [])
