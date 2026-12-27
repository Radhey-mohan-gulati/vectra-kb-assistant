"""The AI that writes text: Groq's free API, called through the OpenAI SDK
(Groq speaks the same protocol, only the base URL differs).

Two models share the work, because the free plan limits each model separately:
- groq_chat_model (large): writes the answers.
- groq_fast_model (small): picks tools, drafts tickets, and is the backup when
  the large model is over its limit or down.

Answers use Structured Outputs (a strict JSON schema), so the model must return
exactly {"answer", "citations", "abstained"}: no free text to parse.
"""

import json
import logging

from openai import APIConnectionError, APIStatusError, OpenAI

from app.config import Settings

log = logging.getLogger("vectra.llm")

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
        "abstained": {"type": "boolean"},
    },
    "required": ["answer", "citations", "abstained"],
    "additionalProperties": False,
}


# Models like to write "fancy" dashes and spaces. They look normal, but an address or a command
# copied from the chat would silently not work, so they become plain characters.
PLAIN = str.maketrans(
    {**dict.fromkeys("\u2010\u2011", "-"), **dict.fromkeys("\u00a0\u2007\u2009\u202f", " ")}
    | dict.fromkeys("\u200b\u2060\ufeff", "")
)


def plain_text(values: dict) -> dict:
    return {k: v.translate(PLAIN) if isinstance(v, str) else v for k, v in values.items()}


class LLMReplyError(Exception):
    """The model returned nothing usable (refusal, cut off, or not JSON)."""


class LLMUnavailableError(Exception):
    """Every model is over its limit or unreachable right now."""


def make_client(settings: Settings) -> OpenAI:
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY is empty. Add it to .env.")
    # No SDK retries: on a rate limit we switch model at once instead of making the user wait.
    return OpenAI(
        api_key=settings.groq_api_key,
        base_url=settings.groq_base_url,
        timeout=settings.groq_timeout_seconds,
        max_retries=0,
    )


class GroqLLM:
    def __init__(self, settings: Settings, client: OpenAI | None = None):
        self.chat_model = settings.groq_chat_model
        self.fast_model = settings.groq_fast_model
        self.effort = settings.groq_reasoning_effort.strip()
        self.temperature = settings.groq_temperature
        self.client = client or make_client(settings)

    def _complete(self, models: list[str], messages: list[dict], **kwargs):
        """Try the models in order. A model listed twice gets a second try after a bad reply (HTTP 400:
        Groq rejected the model's own output), but not after a rate limit or an outage."""
        extra = {"reasoning_effort": self.effort} if self.effort else {}
        down: set[str] = set()
        for model in models:
            if model in down:
                continue
            try:
                resp = self.client.chat.completions.create(
                    model=model, messages=messages, temperature=self.temperature, **extra, **kwargs
                )
                return resp.choices[0], model
            except APIConnectionError as exc:  # includes timeouts
                log.warning("%s unreachable: %s", model, type(exc).__name__)
                down.add(model)
            except APIStatusError as exc:
                if exc.status_code not in (400, 429) and exc.status_code < 500:
                    raise  # e.g. a wrong API key: a real problem that must be visible
                log.warning("%s returned HTTP %s", model, exc.status_code)
                if exc.status_code != 400:
                    down.add(model)
        raise LLMUnavailableError("no model available")

    def generate(self, system_prompt: str, user_prompt: str) -> dict:
        """Return {"answer", "citations", "abstained", "model"}."""
        choice, model = self._complete(
            [self.chat_model, self.fast_model],
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "kb_answer", "strict": True, "schema": ANSWER_SCHEMA},
            },
            max_completion_tokens=1200,
        )
        if getattr(choice.message, "refusal", None):
            raise LLMReplyError("model refused")
        if not choice.message.content:
            raise LLMReplyError(f"empty reply (finish_reason={choice.finish_reason})")
        try:
            return {**plain_text(json.loads(choice.message.content)), "model": model}
        except (json.JSONDecodeError, AttributeError) as exc:
            raise LLMReplyError(f"reply is not valid JSON (finish_reason={choice.finish_reason})") from exc

    def pick_tool(
        self, messages: list[dict], tools: list[dict], force: str | None = None
    ) -> tuple[str, dict]:
        """Let the small model choose exactly one tool. Returns (tool name, arguments)."""
        tool_choice = {"type": "function", "function": {"name": force}} if force else "required"
        choice, _ = self._complete(
            [self.fast_model, self.fast_model, self.chat_model],
            messages,
            tools=tools,
            tool_choice=tool_choice,
            max_completion_tokens=700,
        )
        calls = choice.message.tool_calls or []
        if not calls:
            raise LLMReplyError("no tool was chosen")
        try:
            args = json.loads(calls[0].function.arguments or "{}")
        except json.JSONDecodeError as exc:
            raise LLMReplyError("tool arguments are not valid JSON") from exc
        if not isinstance(args, dict):
            raise LLMReplyError("tool arguments are not an object")
        return calls[0].function.name, plain_text(args)
