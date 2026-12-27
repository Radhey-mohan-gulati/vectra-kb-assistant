"""The shapes of every request and response. FastAPI checks them and builds /docs from them."""

from typing import Literal

from pydantic import BaseModel, Field

from app.config import get_settings
from app.rag import AnswerResult

MAX_QUESTION = get_settings().max_question_chars


class Question(BaseModel):
    question: str = Field(
        ...,
        min_length=1,
        max_length=MAX_QUESTION,
        examples=["What VPN server address should I use when working from home?"],
    )


class Source(BaseModel):
    doc_id: str | None
    title: str | None
    section: str | None
    score: float
    used_in_prompt: bool
    note: str = ""


class Meta(BaseModel):
    request_id: str
    latency_ms: int
    reason: str
    pii_masked: list[str]
    model: str = ""
    cached: bool = False
    sources: list[Source]


class AnswerOut(BaseModel):
    answer: str
    citations: list[str]
    abstained: bool
    meta: Meta

    @classmethod
    def of(cls, r: AnswerResult) -> "AnswerOut":
        meta = Meta(
            request_id=r.request_id,
            latency_ms=r.latency_ms,
            reason=r.reason,
            pii_masked=r.pii_masked,
            model=r.model,
            cached=r.cached,
            sources=[Source(**s) for s in r.sources],
        )
        return cls(**r.public(), meta=meta)


class Turn(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(..., max_length=4000)


class ChatIn(BaseModel):
    message: str = Field(
        ..., min_length=1, max_length=MAX_QUESTION, examples=["My mouse is broken, raise a ticket"]
    )
    history: list[Turn] = Field(default_factory=list, max_length=20)
    want_ticket: bool = Field(False, description="true when the user pressed 'Draft a ticket'")


Category = Literal["Access", "Email", "Network", "Hardware", "Software", "Security", "Other"]
Priority = Literal["P1", "P2", "P3", "P4"]


class TicketIn(BaseModel):
    """A draft. The AI may fill it in, but only a person can send it to POST /tickets."""

    title: str = Field(..., min_length=3, max_length=80)
    category: Category
    priority: Priority
    description: str = Field(..., min_length=3, max_length=1000)


class Sla(BaseModel):
    first_response: str = ""
    resolution: str = ""
    note: str = ""


class TicketOut(TicketIn):
    id: str
    status: str
    created_at: str
    sample: bool
    sla: Sla = Sla()


class ChatOut(BaseModel):
    tool: Literal["search_knowledge_base", "draft_ticket", "check_ticket"]
    chosen_by: Literal["ai", "rule", "fallback"]
    message: str
    searched_for: str = ""
    pii_masked: list[str]
    answer: AnswerOut | None = None
    draft: dict | None = None
    sla: dict[str, Sla] = {}
    ticket: TicketOut | None = None


class TicketList(BaseModel):
    tickets: list[TicketOut]


class Gap(BaseModel):
    question: str
    asked: int
    sample: bool


class GapList(BaseModel):
    gaps: list[Gap]
