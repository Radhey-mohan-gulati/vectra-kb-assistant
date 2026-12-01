"""STEP 5: the web API.

    uvicorn app.api:app --port 8040

GET  /          help-desk page (chat + evidence)
GET  /health    is the service up, which DB, how many vectors
POST /answer    {"question": "..."} -> {"answer", "citations", "abstained", "meta"}
GET  /docs      automatic Swagger docs (try the API in the browser)
"""

import hmac
import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.config import ROOT, get_settings
from app.rag import Assistant, get_assistant

settings = get_settings()
logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("vectra.api")
STATIC_DIR = ROOT / "static"
UNAVAILABLE = "The assistant is temporarily unavailable. Please raise a ticket with the IT Service Desk."


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Warm up at startup: create the clients and check the database once,
    so the first real question is not slow and config problems show immediately."""
    try:
        vectors = get_assistant().store.count()
        log.info("ready: %s vectors in the knowledge base", vectors)
    except Exception as exc:
        log.error("startup check failed (the API still starts; /health shows details): %s", exc)
    yield


app = FastAPI(
    title="Vectra KB Assistant",
    version=__version__,
    description="Answers Vectra Logistics IT questions only from the knowledge base, with citations.",
    lifespan=lifespan,
)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


# ---------- request / response models ----------
class Question(BaseModel):
    question: str = Field(
        ...,
        min_length=1,
        max_length=settings.max_question_chars,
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
    sources: list[Source]


class AnswerOut(BaseModel):
    answer: str
    citations: list[str]
    abstained: bool
    meta: Meta


# ---------- dependencies ----------
def assistant_dep() -> Assistant:
    return get_assistant()


def require_api_key(x_api_key: Annotated[str | None, Header()] = None) -> None:
    expected = get_settings().app_api_key
    if expected and not hmac.compare_digest(x_api_key or "", expected):
        raise HTTPException(status_code=401, detail="Missing or wrong X-API-Key header")


AssistantDep = Annotated[Assistant, Depends(assistant_dep)]


# ---------- middleware + errors ----------
@app.middleware("http")
async def request_id_and_access_log(request: Request, call_next):
    started = time.perf_counter()
    request.state.request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    response = await call_next(request)
    response.headers["X-Request-ID"] = request.state.request_id
    log.info(
        "%s %s -> %s in %dms",
        request.method,
        request.url.path,
        response.status_code,
        int((time.perf_counter() - started) * 1000),
    )
    return response


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    log.exception("unhandled error on %s", request.url.path)
    return JSONResponse(status_code=503, content={"detail": UNAVAILABLE})


# ---------- routes ----------
@app.get("/", include_in_schema=False)
def home():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
def health(assistant: AssistantDep):
    s = get_settings()
    try:
        vectors = assistant.store.count()
    except Exception as exc:  # DB unreachable or not ingested yet
        return JSONResponse(status_code=503, content={"status": "degraded", "error": str(exc)[:200]})
    return {
        "status": "ok" if vectors else "empty_index",
        "version": __version__,
        "vector_store": assistant.store.name,
        "vectors": vectors,
        "chat_model": s.openai_chat_model,
        "embedding_model": s.openai_embedding_model,
        "allowed_statuses": s.allowed_status_list,
        "min_score": s.min_score,
    }


@app.post("/answer", response_model=AnswerOut, dependencies=[Depends(require_api_key)])
def post_answer(body: Question, request: Request, assistant: AssistantDep):
    r = assistant.answer(body.question, request_id=request.state.request_id)
    return {
        **r.public(),
        "meta": {
            "request_id": r.request_id,
            "latency_ms": r.latency_ms,
            "reason": r.reason,
            "pii_masked": r.pii_masked,
            "sources": r.sources,
        },
    }
