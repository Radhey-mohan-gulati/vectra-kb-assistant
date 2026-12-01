"""Thin wrappers around OpenAI: one for embeddings, one for the answer.

The answer uses Structured Outputs (a strict JSON schema), so the model must
return exactly {"answer", "citations", "abstained"}: no free text to parse.
"""

import json
import logging

from openai import OpenAI

from app.config import Settings

log = logging.getLogger("vectra.openai")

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


class LLMReplyError(Exception):
    """The model returned nothing usable (refusal, cut off, or not JSON)."""


def make_client(settings: Settings) -> OpenAI:
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is empty. Add it to .env.")
    return OpenAI(api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds, max_retries=2)


class OpenAIEmbedder:
    def __init__(self, settings: Settings, client: OpenAI | None = None):
        self.model = settings.openai_embedding_model
        self.batch_size = settings.embedding_batch_size
        self.client = client or make_client(settings)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed in batches, so a large KB never exceeds the per-request limit."""
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            resp = self.client.embeddings.create(model=self.model, input=batch)
            vectors.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return vectors


class OpenAIAnswerer:
    def __init__(self, settings: Settings, client: OpenAI | None = None):
        self.model = settings.openai_chat_model
        self.effort = settings.openai_reasoning_effort.strip()
        self.client = client or make_client(settings)

    def generate(self, system_prompt: str, user_prompt: str) -> dict:
        extra = {"reasoning_effort": self.effort} if self.effort else {}
        resp = self.client.chat.completions.create(
            model=self.model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "kb_answer", "strict": True, "schema": ANSWER_SCHEMA},
            },
            max_completion_tokens=1500,
            **extra,
        )
        choice = resp.choices[0]
        msg = choice.message
        if getattr(msg, "refusal", None):
            raise LLMReplyError("model refused")
        if not msg.content:
            raise LLMReplyError(f"empty reply (finish_reason={choice.finish_reason})")
        try:
            return json.loads(msg.content)
        except json.JSONDecodeError as exc:
            raise LLMReplyError(f"reply is not valid JSON (finish_reason={choice.finish_reason})") from exc
