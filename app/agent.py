"""The help-desk agent: reads the message, picks ONE tool, and code runs it.

  search_knowledge_base  -> the guarded RAG pipeline in rag.py (cited answer or "not covered")
  draft_ticket           -> fills in a ticket for the user to check. NOTHING is saved
                            until the user presses "Create ticket" (POST /tickets)
  check_ticket           -> looks up one of the visitor's tickets

The AI only chooses and fills in arguments. It can never save, change or delete
anything itself, and every argument is checked in code before it is used.
"""

import json
import logging
import re
from dataclasses import dataclass, field

from app import prompts
from app.config import Settings
from app.llm import LLMReplyError, LLMUnavailableError
from app.privacy import mask_pii
from app.rag import AnswerResult, Assistant
from app.tickets import CATEGORIES, PRIORITIES, TICKET_ID, TicketStore, priority_policy, sla_for

log = logging.getLogger("vectra.agent")

SEARCH, DRAFT, CHECK = "search_knowledge_base", "draft_ticket", "check_ticket"
MAX_TURNS = 6
MAX_TURN_CHARS = 600
# A ticket is drafted only when the person asked for one, or said yes to the offer.
# Everything else is looked up first, whatever the AI prefers.
ASKED_FOR_TICKET = re.compile(
    r"\b(tickets?|complaint|escalate|human|person|someone|engineer|technician"
    r"|(raise|log|open|create) (it|this|one))\b",
    re.IGNORECASE,
)
SAID_YES = re.compile(
    r"^\W*(yes|yeah|yep|ok|okay|sure|please|go ahead|do it|haan?|ji|theek)\b", re.IGNORECASE
)
# Reasons that mean "the KB has no article for this" (not an AI hiccup): listed as KB gaps.
GAP_REASONS = {"no_relevant_articles", "model_abstained", "no_valid_citation"}


def _tool(name: str, description: str, properties: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": list(properties)},
        },
    }


TOOLS = [
    _tool(
        SEARCH,
        "Look up the answer in the IT knowledge base.",
        {"question": {"type": "string", "description": "The full question, understandable on its own"}},
    ),
    _tool(
        DRAFT,
        "Prepare an IT ticket for the user to check and confirm.",
        {
            "title": {"type": "string"},
            "category": {"type": "string", "enum": CATEGORIES},
            "priority": {"type": "string", "enum": PRIORITIES},
            "description": {"type": "string"},
        },
    ),
    _tool(CHECK, "Look up the status of an existing ticket.", {"ticket_id": {"type": "string"}}),
]


@dataclass
class AgentReply:
    tool: str
    chosen_by: str  # "ai", "rule" (obvious case, no AI needed) or "fallback" (AI unavailable)
    result: AnswerResult | None = None  # search_knowledge_base
    searched_for: str = ""  # the question as understood from the chat, when it was a follow-up
    draft: dict | None = None  # draft_ticket
    sla: dict = field(default_factory=dict)  # promised times per priority, shown next to the draft
    ticket: dict | None = None  # check_ticket
    message: str = ""
    pii_masked: list[str] = field(default_factory=list)


class Agent:
    def __init__(self, settings: Settings, assistant: Assistant, tickets: TicketStore):
        self.assistant = assistant
        self.tickets = tickets
        self.policy = priority_policy(settings.path(settings.kb_dir), settings.escalation_doc_id)
        self.system = prompts.ROUTER_PROMPT + "\n\n" + prompts.ticket_rules(self.policy)

    def handle(
        self,
        message: str,
        history: list[dict] | None = None,
        visitor: str = "",
        want_ticket: bool = False,
        request_id: str | None = None,
    ) -> AgentReply:
        masked, pii = mask_pii(message.strip())
        turns = [
            {"role": t["role"], "content": mask_pii(t["text"])[0][:MAX_TURN_CHARS]}
            for t in (history or [])[-MAX_TURNS:]
            if t["text"].strip()
        ]
        tool, args, chosen_by = self.choose(masked, turns, want_ticket)
        log.info(json.dumps({"event": "agent", "request_id": request_id, "tool": tool, "by": chosen_by}))

        if tool == CHECK:
            reply = self._check(visitor, str(args.get("ticket_id", "")))
        elif tool == DRAFT:
            reply = self.draft(args, masked, turns)
        else:
            # First message: search with the user's own words. Follow-up: use the completed question.
            question = str(args.get("question") or "").strip() if turns else ""
            reply = self._search(question or message, visitor, request_id)
            reply.searched_for = question if question and question.lower() != masked.lower() else ""
        reply.chosen_by = chosen_by
        reply.pii_masked = pii
        return reply

    # ---------- choosing ----------
    def choose(self, masked: str, turns: list[dict], want_ticket: bool) -> tuple[str, dict, str]:
        if not want_ticket:
            if TICKET_ID.search(masked):
                return CHECK, {"ticket_id": masked}, "rule"
            if not turns and self.assistant.cached_answer(masked):
                return SEARCH, {}, "rule"  # already answered this exact question: save the AI quota
        messages = [{"role": "system", "content": self.system}, *turns, {"role": "user", "content": masked}]
        try:
            tool, args = self.assistant.llm.pick_tool(messages, TOOLS, force=DRAFT if want_ticket else None)
        except (LLMReplyError, LLMUnavailableError) as exc:
            log.warning("tool choice failed, using the default: %s", exc)
            return (DRAFT, {}, "fallback") if want_ticket else self._search_by_rule(masked, turns, "fallback")
        if want_ticket:
            return DRAFT, args, "rule"
        if tool == DRAFT and not (ASKED_FOR_TICKET.search(masked) or (turns and SAID_YES.search(masked))):
            return self._search_by_rule(masked, turns, "rule")
        if tool not in (SEARCH, DRAFT, CHECK):
            return self._search_by_rule(masked, turns, "fallback")
        return tool, args, "ai"

    @staticmethod
    def _search_by_rule(masked: str, turns: list[dict], chosen_by: str) -> tuple[str, dict, str]:
        """Search without the AI's help. A short follow-up ("on linux too?") means little alone,
        so the previous question is added to it."""
        previous = next((t["content"] for t in reversed(turns) if t["role"] == "user"), "")
        short = len(masked.split()) <= 7
        return SEARCH, {"question": f"{previous} {masked}" if previous and short else masked}, chosen_by

    # ---------- tools ----------
    def _search(self, question: str, visitor: str, request_id: str | None) -> AgentReply:
        result = self.assistant.answer(question, request_id=request_id)
        if result.reason in GAP_REASONS:
            self.tickets.record_gap(visitor, mask_pii(question.strip())[0][:300])
        return AgentReply(tool=SEARCH, chosen_by="", result=result, message=result.answer)

    def draft(self, args: dict, masked: str, turns: list[dict]) -> AgentReply:
        # If the AI is unavailable, start from the user's own last message so the form still helps.
        said = next((t["content"] for t in reversed(turns) if t["role"] == "user"), masked)
        category, priority = str(args.get("category", "")), str(args.get("priority", "")).upper()
        draft = {
            "title": (mask_pii(str(args.get("title") or said))[0].strip())[:80],
            "category": category if category in CATEGORIES else "Other",
            "priority": priority if priority in PRIORITIES else "P3",
            "description": (mask_pii(str(args.get("description") or said))[0].strip())[:1000],
        }
        return AgentReply(
            tool=DRAFT,
            chosen_by="",
            draft=draft,
            sla={p: sla_for(p, self.policy) for p in PRIORITIES},
            message="Here is your ticket. Please check the details, then press Create ticket.",
        )

    def _check(self, visitor: str, ticket_id: str) -> AgentReply:
        ticket = self.tickets.get(visitor, ticket_id)
        if ticket:
            sla = sla_for(ticket["priority"], self.policy)
            message = f"{ticket['id']} is **{ticket['status']}** ({ticket['priority']}): {ticket['title']}."
            if sla and ticket["status"] != "Resolved":
                message += f" The {ticket['priority']} resolution target is {sla['resolution']}."
        elif TICKET_ID.search(ticket_id):
            message = "I couldn't find that ticket among yours. Check the number in the Tickets tab."
        else:
            message = (
                "Which ticket? Send me its number, for example VL-1001. All yours are in the Tickets tab."
            )
        return AgentReply(tool=CHECK, chosen_by="", ticket=ticket, message=message)
