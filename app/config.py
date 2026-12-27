"""All settings come from environment variables (or the .env file).

Nothing secret is written in code. Change behaviour by editing .env, not Python.
Values are validated at startup, so a typo fails fast instead of on the first question.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8", extra="ignore")

    # --- Groq (writes answers, picks tools) ---
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_chat_model: str = "openai/gpt-oss-120b"
    groq_fast_model: str = "openai/gpt-oss-20b"  # tool choice, ticket drafts, backup writer
    groq_reasoning_effort: str = "low"  # leave empty to not send it
    groq_temperature: float = Field(0.1, ge=0.0, le=2.0)  # low = the same question gets the same answer
    groq_timeout_seconds: float = Field(30.0, gt=0)

    # --- Embeddings (hosted by Pinecone, same key as the database) ---
    embedding_model: str = "llama-text-embed-v2"
    embedding_batch_size: int = Field(96, ge=1, le=96)  # 96 = Pinecone's limit per request

    # --- Vector database ---
    vector_store: Literal["pinecone", "local"] = "pinecone"
    pinecone_api_key: str = ""
    pinecone_index: str = "vectra-kb-v2"
    pinecone_namespace: str = "kb"
    pinecone_cloud: str = "aws"
    pinecone_region: str = "us-east-1"
    pinecone_timeout_seconds: float = Field(6.0, gt=0)  # per try: a stale connection must not hang a chat
    local_index_path: str = "data/local_index.json"

    # --- Knowledge base + retrieval ---
    kb_dir: str = "kb"
    allowed_statuses: str = "current"  # comma separated
    top_k: int = Field(5, ge=1, le=20)
    min_score: float = Field(0.24, ge=0.0, le=1.0)  # below this similarity we don't ask the LLM
    quote_min_score: float = Field(0.35, ge=0.0, le=1.0)  # AI down: quote the KB only if this close
    escalation_doc_id: str = "KB-003"  # P1 policy article, attached when the best chunk mentions P1

    # --- Tickets ---
    database_path: str = "data/vectra.db"

    # --- API ---
    daily_messages_per_visitor: int = Field(40, ge=1)  # these two protect the free AI quota
    daily_messages_total: int = Field(400, ge=1)
    app_api_key: str = ""  # if set, POST /answer needs header X-API-Key
    max_question_chars: int = Field(1000, ge=10, le=5000)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @property
    def allowed_status_list(self) -> list[str]:
        return [s.strip().lower() for s in self.allowed_statuses.split(",") if s.strip()]

    def path(self, value: str) -> Path:
        """Resolve a path from .env relative to the project folder."""
        p = Path(value)
        return p if p.is_absolute() else ROOT / p


@lru_cache
def get_settings() -> Settings:
    return Settings()
