/** Draws the conversation: questions, answers, ticket drafts and errors. */

import { createTicket } from "./api.js";
import { $, ICON, esc, markdown } from "./dom.js";
import { label } from "./label.js";

const CHOSEN_BY = { ai: "The agent chose to search the articles", rule: "Searched the articles by a fixed rule", fallback: "Searched the articles by default, the agent was unavailable" };
const REASON = {
  answered: "Answered from the articles",
  no_relevant_articles: "Nothing was close enough, so the AI wasn't asked",
  model_abstained: "The AI read the closest articles and found no answer",
  no_valid_citation: "Blocked: the answer had no real source",
  unsafe_answer_blocked: "Blocked: unsafe advice",
  llm_reply_unusable: "The AI's reply was unusable",
  quoted_from_kb: "Quoted word for word, the AI is over its free limit",
  ai_unavailable: "The AI is over its free limit",
};
const CATEGORIES = ["Access", "Email", "Network", "Hardware", "Software", "Security", "Other"];
const PRIORITIES = ["P1", "P2", "P3", "P4"];

const messages = $("#messages");
const thread = $("#thread");

function scrollTo(node) {
  // Show the start of a long reply, not its end.
  thread.scrollTo({ top: node.offsetTop - 24, behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
}

function add(className, html) {
  const node = document.createElement("div");
  node.className = className;
  node.innerHTML = html;
  messages.append(node);
  return node;
}

export function clear() {
  messages.replaceChildren();
}

export function showQuestion(text) {
  scrollTo(add("question", esc(text)));
}

export function showWaiting() {
  const node = add("reply waiting", '<p class="wait">Checking the articles</p>');
  const slow = setTimeout(() => { $(".wait", node).textContent = "Waking the free demo server, up to a minute"; }, 6000);
  node.done = () => { clearTimeout(slow); node.className = "reply"; };
  return node;
}

const privacy = (masked) => (masked.length
  ? `<p class="privacy">${ICON.lock}Kept private: ${esc(masked.join(", ").replaceAll("_", " "))}</p>` : "");

/** The technical detail behind an answer, closed by default. */
function evidence(chat, gate) {
  const { meta } = chat.answer;
  const rows = meta.sources.map((s) => `<li class="${s.used_in_prompt ? "used" : ""}">
      <b>${esc(s.doc_id)}</b><span>${esc(s.title)}<small>${esc(s.section)}${s.note ? `, added as ${esc(s.note)}` : ""}</small></span>
      <i class="bar"><i data-width="${Math.max(2, Math.min(100, s.score * 100))}"></i></i><output>${s.score.toFixed(2)}</output></li>`).join("");
  const speed = meta.cached ? "Saved answer, no AI call" : `${(meta.latency_ms / 1000).toFixed(1)} seconds`;
  return `<details><summary>How this was answered</summary>
      <p>${esc(CHOSEN_BY[chat.chosen_by] ?? "")}${chat.searched_for ? `, for “${esc(chat.searched_for)}”` : ""}. ${esc(REASON[meta.reason] ?? meta.reason)}. ${speed}${meta.model ? `, ${esc(meta.model)}` : ""}.</p>
      ${rows ? `<p>Closeness of each article section to the question. Below ${gate.toFixed(2)} it isn't shown to the AI.</p><ul class="evidence">${rows}</ul>` : ""}
    </details>`;
}

function showAnswer(node, chat, { gate, onTicket }) {
  const { answer, citations, abstained, meta } = chat.answer;
  const titles = Object.fromEntries(meta.sources.map((s) => [s.doc_id, s.title]));
  const sources = citations.map((id) => `<li><b>${esc(id)}</b> ${esc(titles[id] ?? "")}</li>`).join("");
  node.innerHTML = `<div class="answer">${markdown(answer)}</div>
    ${sources ? `<ul class="sources" aria-label="Sources">${sources}</ul>` : ""}
    ${privacy(chat.pii_masked)}
    <div class="actions">
      <button class="${abstained ? "btn" : "btn quiet"}" type="button">${abstained ? "Draft a ticket" : "Still stuck? Draft a ticket"}</button>
    </div>
    ${evidence(chat, gate)}`;
  // Widths are set from code because the security policy forbids inline styles.
  node.querySelectorAll("[data-width]").forEach((bar) => { bar.style.width = `${bar.dataset.width}%`; });
  $(".actions button", node).addEventListener("click", onTicket);
}

const options = (list, selected) => list.map((v) => `<option${v === selected ? " selected" : ""}>${v}</option>`).join("");

/** The agent's draft as a form. Nothing is saved until the person presses Create ticket. */
function showDraft(node, chat, { onCreated }) {
  const { draft, sla } = chat;
  const id = `t${Date.now()}`;
  node.innerHTML = `<div class="answer"><p>${esc(chat.message)}</p></div>
    ${privacy(chat.pii_masked)}
    <form class="draft">
      <label for="${id}-title">Title</label>
      <input id="${id}-title" name="title" required minlength="3" maxlength="80" value="${esc(draft.title)}">
      <div class="pair">
        <div><label for="${id}-cat">Category</label><select id="${id}-cat" name="category">${options(CATEGORIES, draft.category)}</select></div>
        <div><label for="${id}-prio">Priority</label><select id="${id}-prio" name="priority">${options(PRIORITIES, draft.priority)}</select></div>
      </div>
      <p class="promise" aria-live="polite"></p>
      <label for="${id}-desc">What happened</label>
      <textarea id="${id}-desc" name="description" required minlength="3" maxlength="1000" rows="3">${esc(draft.description)}</textarea>
      <div class="actions"><button class="btn" type="submit">Create ticket</button><span class="error" role="alert"></span></div>
    </form>`;
  const form = $("form", node);
  const promise = () => {
    const s = sla[form.elements.priority.value];
    $(".promise", form).textContent = s?.resolution ? `First response in ${s.first_response}, fixed within ${s.resolution}. From article KB-003.` : "";
  };
  form.elements.priority.addEventListener("change", promise);
  promise();
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("button", form);
    button.disabled = true;
    try {
      const ticket = await createTicket(Object.fromEntries(new FormData(form)));
      showCreated(node, ticket);
      onCreated(ticket);
    } catch (err) {
      $(".error", form).textContent = err.message;
      button.disabled = false;
    }
  });
}

function showCreated(node, ticket) {
  node.innerHTML = `<div class="answer"><p>Ticket ${esc(ticket.id)} is created.</p></div>
    ${ticket.sla.note ? `<p class="urgent">${ICON.alert}${esc(ticket.sla.note)}</p>` : ""}
    ${label(ticket)}`;
  scrollTo(node);
}

export function showReply(node, chat, handlers) {
  node.done();
  if (chat.draft) showDraft(node, chat, handlers);
  else if (chat.answer) showAnswer(node, chat, handlers);
  else node.innerHTML = `<div class="answer">${markdown(chat.message)}</div>${chat.ticket ? label(chat.ticket) : ""}`;
  scrollTo(node.previousElementSibling ?? node);
}

export function showError(node, message, onRetry) {
  node.done();
  node.innerHTML = `<p class="urgent">${ICON.alert}${esc(message)}</p><div class="actions"><button class="btn quiet" type="button">Try again</button></div>`;
  $("button", node).addEventListener("click", onRetry);
}
