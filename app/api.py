"""STEP 5: the web API.

    uvicorn app.api:app --port 8040

GET  /          help-desk page (chat, tickets, KB gaps)
GET  /health    is the service up, which DB, how many vectors
POST /answer    {"question": "..."} -> {"answer", "citations", "abstained", "meta"}
POST /chat      the agent: picks a tool (search the KB, draft a ticket, check a ticket)
POST /tickets   create a ticket. Only called when a person presses "Create ticket"
GET  /tickets   the visitor's own tickets + the shared samples
GET  /gaps      questions the KB couldn't answer = articles worth writing
GET  /docs      automatic Swagger docs (try the API in the browser)

Request shapes live in schemas.py, protection in security.py.
"""

import logging
import sys
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict
from functools import lru_cache
from typing import Annotated

from fastapi import Depends, FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app import __version__
from app.agent import Agent
from app.config import ROOT, get_settings
from app.privacy import mask_pii
from app.rag import Assistant, get_assistant
from app.schemas import AnswerOut, ChatIn, ChatOut, GapList, Question, TicketIn, TicketList, TicketOut
from app.security import (
    SettingsDep,
    Visitor,
    body_problem,
    require_api_key,
    safe_request_id,
    security_headers,
    within_daily_limit,
)
from app.tickets import TicketStore, sla_for

logging.basicConfig(
    level=get_settings().log_level,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("vectra.api")
STATIC_DIR = ROOT / "static"
UNAVAILABLE = "The assistant is temporarily unavailable. Please raise a ticket with the IT Service Desk."


@lru_cache(maxsize=1)
def get_agent() -> Agent:
    s = get_settings()
    return Agent(s, get_assistant(), TicketStore(s.database_path))


AssistantDep = Annotated[Assistant, Depends(get_assistant)]
AgentDep = Annotated[Agent, Depends(get_agent)]
READ = [Depends(require_api_key)]
WRITE = [Depends(require_api_key), Depends(within_daily_limit)]


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Warm up at startup: create the clients and check the database once,
    so the first real question is not slow and config problems show immediately."""
    try:
        log.info("ready: %s vectors in the knowledge base", get_agent().assistant.store.count())
    except Exception as exc:
        log.error("startup check failed (the API still starts, see /health): %s", exc)
    yield


app = FastAPI(
    title="Vectra KB Assistant",
    version=__version__,
    description="Answers Vectra Logistics IT questions only from the knowledge base, with citations, "
    "and drafts tickets that a person confirms.",
    lifespan=lifespan,
    redoc_url=None,
)
app.add_middleware(GZipMiddleware, minimum_size=1000)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def protect_and_log(request: Request, call_next):
    """Runs around every request: ID, size check, errors, security headers and one log line."""
    started = time.perf_counter()
    request.state.request_id = safe_request_id(request.headers.get("x-request-id")) or uuid.uuid4().hex[:12]
    problem = body_problem(request)
    if problem:
        response = JSONResponse(status_code=problem[0], content={"detail": problem[1]})
    else:
        try:
            response = await call_next(request)
        except Exception:
            log.exception("unhandled error on %s (request %s)", request.url.path, request.state.request_id)
            response = JSONResponse(status_code=503, content={"detail": UNAVAILABLE})
    response.headers["X-Request-ID"] = request.state.request_id
    for name, value in security_headers(request.url.path).items():
        response.headers[name] = value
    # Files are re-checked on every visit (a cheap "not modified"), so an update shows at once.
    response.headers.setdefault("Cache-Control", "no-cache" if request.method == "GET" else "no-store")
    ms = int((time.perf_counter() - started) * 1000)
    log.info("%s %s -> %s in %dms", request.method, request.url.path, response.status_code, ms)
    return response


# ---------- routes ----------
@app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
def home():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(STATIC_DIR / "icon.svg", media_type="image/svg+xml")


@app.get("/live", include_in_schema=False)
def live():
    """For the host's frequent checks: is the process up? Calls nothing outside, so a short
    Pinecone problem never makes the host restart a healthy server."""
    return {"status": "ok"}


@app.get("/health")
def health(assistant: AssistantDep, s: SettingsDep):
    try:
        vectors = assistant.store.count()
    except Exception as exc:  # DB unreachable or not ingested yet: details go to the log, not to visitors
        log.error("health check failed: %s", exc)
        return JSONResponse(status_code=503, content={"status": "degraded"})
    return {
        "status": "ok" if vectors else "empty_index",
        "version": __version__,
        "vector_store": assistant.store.name,
        "vectors": vectors,
        "chat_model": s.groq_chat_model,
        "agent_model": s.groq_fast_model,
        "embedding_model": s.embedding_model,
        "allowed_statuses": s.allowed_status_list,
        "min_score": s.min_score,
    }


@app.post("/answer", dependencies=WRITE)
def post_answer(body: Question, request: Request, assistant: AssistantDep) -> AnswerOut:
    return AnswerOut.of(assistant.answer(body.question, request_id=request.state.request_id))


@app.post("/chat", dependencies=WRITE)
def post_chat(body: ChatIn, request: Request, agent: AgentDep, visitor: Visitor) -> ChatOut:
    reply = agent.handle(
        body.message,
        history=[t.model_dump() for t in body.history],
        visitor=visitor,
        want_ticket=body.want_ticket,
        request_id=request.state.request_id,
    )
    fields = {k: v for k, v in asdict(reply).items() if k != "result"}
    return ChatOut(**fields, answer=AnswerOut.of(reply.result) if reply.result else None)


@app.post("/tickets", status_code=201, dependencies=WRITE)
def create_ticket(body: TicketIn, agent: AgentDep, visitor: Visitor) -> TicketOut:
    ticket = agent.tickets.create(
        visitor=visitor,
        title=mask_pii(body.title.strip())[0],
        category=body.category,
        priority=body.priority,
        description=mask_pii(body.description.strip())[0],
    )
    return TicketOut(**ticket, sla=sla_for(ticket["priority"], agent.policy))


@app.get("/tickets", dependencies=READ)
def list_tickets(agent: AgentDep, visitor: Visitor) -> TicketList:
    return TicketList(tickets=agent.tickets.visible(visitor))


@app.get("/gaps", dependencies=READ)
def list_gaps(agent: AgentDep, visitor: Visitor) -> GapList:
    return GapList(gaps=agent.tickets.gaps(visitor))
