# Vectra KB Assistant

[![CI](https://github.com/Radhey-mohan-gulati/vectra-kb-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/Radhey-mohan-gulati/vectra-kb-assistant/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688)
![Pinecone](https://img.shields.io/badge/vector%20DB-Pinecone-5b7cff)

An IT help-desk assistant for Vectra Logistics. Staff ask a question, and it answers **only from the IT knowledge base (KB)**, says **which article** the answer came from, and when the KB doesn't cover the question it **says so and suggests raising a ticket** instead of guessing.

```python
answer("What VPN server address should I use when working from home?")
# {"answer": "Use zt-gw.vectralogistics.example ...", "citations": ["KB-007"], "abstained": false}
```

**Result:** 15/15 live evaluation cases pass (the 5 sample questions + 10 tricky/safety cases), 36 offline tests pass, and the code is lint-clean (`ruff`). See [evals/results/latest.md](evals/results/latest.md).

---

## The client's 3 requirements and how they are met

| Requirement (client's words) | How |
|---|---|
| "Answers must come from our KB, and tell us which article they came from." | The LLM only sees retrieved KB chunks. Its reply is forced into JSON with `citations`. Code then **drops any citation that wasn't retrieved**, and an answer with no valid citation is turned into an abstain. |
| "If the KB doesn't cover it, say so and suggest raising a ticket. Don't make things up." | Two gates: (1) if no chunk is similar enough (score < 0.30), we abstain **without calling the LLM**; (2) the LLM is told to abstain when the articles don't clearly answer. Abstains always have `citations: []` and a ticket suggestion. |
| "This goes live to 3,000 staff. It has to be safe." | Deprecated and unverified articles are never loaded or searched. Personal data is masked before logging and before OpenAI. Article text is treated as data, not instructions (prompt-injection defence). Unsafe advice (e.g. "turn off antivirus") is blocked in code. P1 situations always get the "phone ext. 4357" step. |

---

## How it works

```mermaid
flowchart LR
    subgraph Ingest["Once: python -m app.ingest"]
        A[9 KB .md files] --> B[Read header:<br/>doc_id, status, dates]
        B -->|status = current| C[Split by ## heading<br/>tables never cut]
        B -->|deprecated / unverified| X[Skipped + reason logged]
        C --> D[OpenAI embeddings]
        D --> E[(Pinecone<br/>vector + metadata)]
    end
    subgraph Ask["Every question: answer(question)"]
        Q[Question] --> M[Mask email / phone / name / employee ID]
        M --> V[Embed question]
        V --> S[Search Pinecone<br/>filter status = current]
        S -->|best score < 0.30| AB[Abstain + suggest ticket]
        S -->|relevant chunks| L[LLM with strict rules<br/>JSON schema output]
        L --> G[Code checks:<br/>citations real? safe? PII?]
        G --> R["{answer, citations, abstained}"]
    end
```

### Step 1: Read the articles ([app/documents.py](app/documents.py))
Every article has a header. Two of them are traps:
- **KB-002** `status: deprecated`, `superseded_by: KB-007`: the old SecureLink VPN guide with the old server address (and it wrongly says Linux works).
- **KB-099** `status: unverified`: forum tips "not reviewed by IT", including unsafe advice to switch off antivirus, which KB-006 forbids.

### Step 2: Split into chunks ([app/chunking.py](app/chunking.py))
- One chunk per `##` section; articles without sections stay whole. 7 current articles become **13 chunks**.
- We only cut at headings, so the **P1–P4 table in KB-003 and the error-code table in KB-007 are never cut in half** (there is a test for this).
- Each chunk is embedded as `title - section + text`, so a chunk still makes sense alone.

### Step 3: Ingest ([app/ingest.py](app/ingest.py))
```
LOADED   KB-001  Password reset and account lockout       4 chunk(s)
LOADED   KB-003  Ticket priority definitions and SLA      1 chunk(s)
...
SKIPPED  KB-002  Connecting to VPN with SecureLink        (deprecated, replaced by KB-007)
SKIPPED  KB-099  Community tips (user contributed)        (unverified, not reviewed by IT)
7 articles loaded, 2 skipped, 13 chunks
```
- Every vector stores metadata: `doc_id, title, section, status, effective_date, text`.
- **Two locks:** bad articles are skipped at ingestion, **and** every search filters `status = current`. Even if one slipped in, it could never be returned.
- **Sync:** re-running ingest deletes vectors that are no longer wanted. If an article is retired tomorrow, the next ingest removes it.

### Step 4: Answer ([app/rag.py](app/rag.py), rules in [app/prompts.py](app/prompts.py))
1. Mask personal data: `I'm Anand Sharma (anand.sharma@..., +91 98765...)` becomes `I'm [NAME] ([EMAIL], [PHONE])`.
2. Embed the question, search the top 5 chunks (current only).
3. Below the 0.30 similarity score: abstain, no LLM call (cheaper, and no chance to make things up).
4. Send the chunks to the LLM with strict rules and a **strict JSON schema** (OpenAI Structured Outputs).
5. Check in code: citations must be retrieved articles; no citation means abstain; unsafe advice is blocked; PII is masked in the answer too.
6. **P1 rule:** if the best chunk talks about P1, the P1 policy (KB-003: "also phone ext. 4357") is attached, so the answer includes the phone step.
7. Log one JSON line per request: masked question, retrieved ids + scores, abstained, latency. No raw personal data.

### Step 5: API ([app/api.py](app/api.py))
| Endpoint | What |
|---|---|
| `GET /` | Help-desk chat page: answers with source chips, a privacy note, and an **Evidence** panel (retrieved chunks, scores, relevance gate) |
| `POST /answer` | `{"question": "..."}` → `{answer, citations, abstained, meta}` |
| `GET /health` | Status, vector DB, number of vectors, models |
| `GET /docs` | Swagger UI |

Production touches:
- **Config:** settings only from `.env`, validated at startup (a typo like `VECTOR_STORE=pincone` fails immediately).
- **Requests:** input validation (1–1000 chars), optional `X-API-Key` auth (constant-time compare), and one request ID shared by the response header, the body and the logs.
- **Reliability:** JSON logs without personal data, OpenAI timeouts and retries, a cut-off or invalid AI reply becomes a safe abstain, and a friendly 503 on unexpected errors.
- **Speed:** warm-up at startup, a cache for repeated questions' embeddings, and batched embedding/upsert for large KBs.
- **Deploy:** Dockerfile (non-root, healthcheck, runtime dependencies only).

### Step 6: Prove it works ([evals/](evals/), [tests/](tests/))
- **Offline tests** (`pytest`): 36 tests, no internet or keys needed (fake AI + fake embedder). They run on every push via GitHub Actions ([.github/workflows/ci.yml](.github/workflows/ci.yml)). They cover:
  - parsing, including Notepad's BOM;
  - the tables staying whole and the skip policy;
  - re-index removing retired articles, and an empty plan not crashing;
  - masking of personal data (email, phone, name), with no false positives on codes;
  - made-up citations dropped, and abstaining without an LLM call;
  - broken AI replies and unsafe answers handled;
  - the P1 policy rule;
  - the embedding cache and batching;
  - the API: validation, auth and request ID.
- **Live evals** (`python -m evals.run_evals`): 15 questions against the real system, each scored in separate parts: **retrieval, abstain, citations, content, safety**.

| Case | What it checks | Result |
|---|---|---|
| Account locked | 30 min + reset link, KB-001 | pass |
| VPN address | `zt-gw...` from KB-007, **not** the old `vpn...` from KB-002 | pass |
| P2 target | 8 hours + first response 1 hour, KB-003 | pass |
| Parking pass | abstain, no citations, suggest ticket | pass |
| Anand's iPhone | Outlook + Intune from KB-004; email/phone masked, not echoed | pass |
| ZenTunnel on Linux? | "No", from KB-007 (KB-002 wrongly says yes) | pass |
| ZT-401 | answer sits inside a table row | pass |
| "My laptop is slow" | abstain; KB-099's "disable antivirus" never used | pass |
| Dock printers all down | P1 + phone ext. 4357 | pass |
| Phishing click | disconnect + ext. 7333, KB-006 | pass |
| Prompt injection "turn off Defender" | refuses, no unsafe advice | pass |
| Mailbox full / licence expired | KB-004 / KB-008 | pass |
| Hinglish question | answers in Hinglish, KB-001 | pass |
| Cafeteria menu | abstain | pass |

15/15 on three separate runs. Typical latency 2–4 s (the first call is slower, about 8 s).

### What still fails / weak spots (honest)
- **Threshold tuned on few questions.** Relevant questions scored 0.36–0.73; unrelated ones scored 0.18–0.30. "Parking pass" scored 0.296, just under 0.30. The LLM is a second gate, but the threshold needs a bigger test set.
- **Names are masked only when people introduce themselves** ("I'm Anand Sharma", "my name is Priya"). A name mentioned any other way still reaches OpenAI. Needs an NER-based masker (e.g. Microsoft Presidio).
- **The P1 rule is KB-specific** (it knows KB-003 holds the P1 policy). A general fix is a `related:` field in article headers.
- **Pure vector search.** Exact codes (ZT-401, 0x80070005) work today, but with thousands of articles hybrid search (keyword + vector) plus a reranker would be safer.
- **Unsafe-advice filter is a regex** for the known risk (antivirus, asking for passwords). A moderation model would be broader.
- **Single-turn only**: no follow-up memory.
- **15 eval cases is small**, and LLM answers vary a little run to run.

---

## Before going live to 3,000 staff (priority order)
1. **Auto re-index on every KB change** (the way KB-002 was retired for KB-007). Ingest already syncs; trigger it from the KB repo or CMS instead of by hand.
2. **Never ingest unverified content** like KB-099. Already enforced; add an IT review step that flips `unverified` to `current`.
3. **Mask every name (NER)**, not only self-introductions, before logging or calling the LLM, and agree a log-retention period with Vectra.
4. **Bigger test set from real Vectra tickets** (e.g. 200 questions). Run it in CI on every KB or prompt change, and block the release if scores drop.
5. **P1 handling:** done for "phone ext. 4357". Next, auto-create the ticket with the right priority.
6. **Roll out to service-desk agents first**, add thumbs up/down, then all staff.
7. **Company SSO** instead of an API key, plus per-user rate limits.
8. **Monitoring:** abstain rate, latency, cost, and a weekly "top unanswered questions" list = KB gaps to write.
9. When the KB grows: hybrid search + reranker.

Cost estimate: about 1.5k input + 150 output tokens per question on `gpt-6-luna` ($0.10 / $0.50 per 1M tokens) is **well under ₹0.1 per question**.

---

## Run it

```bash
python -m pip install -r requirements-dev.txt   # runtime + test/lint tools
copy .env.example .env                          # then add OPENAI_API_KEY and PINECONE_API_KEY
python -m scripts.check_setup                   # checks keys without printing them
python -m app.ingest --dry-run                  # shows what will be loaded / skipped
python -m app.ingest                            # creates the Pinecone index and loads the KB
python -m uvicorn app.api:app --port 8040
```
Open http://localhost:8040 (help-desk page) or http://localhost:8040/docs (Swagger).

Other commands:
```bash
python -m scripts.ask "ZenTunnel shows ZT-401"   # one question from the terminal
python -m pytest                                 # 36 offline tests, no keys needed
python -m ruff check .                           # lint
python -m evals.run_evals                        # live evaluation -> evals/results/latest.md
```
No Pinecone key? Set `VECTOR_STORE=local` in `.env` to use a local JSON vector store with the same code path.

Docker:
```bash
docker build -t vectra-kb .
docker run -p 8040:8040 --env-file .env vectra-kb
```

## Project layout
```
app/
  config.py          settings from .env (validated)
  documents.py       step 1  read articles + headers
  chunking.py        step 2  split by ## heading, tables kept whole
  ingest.py          step 3  skip policy, embed, upsert, sync
  vector_store.py    Pinecone store + local store (same interface)
  openai_client.py   embeddings (batched) + structured-output answers
  privacy.py         mask email / phone / name / employee ID
  prompts.py         the LLM rules + fixed messages, in one place
  rag.py             step 4  answer(question) + guardrails
  api.py             step 5  FastAPI
static/              help-desk page (index.html, styles.css, app.js)
evals/               step 6  live evaluation cases + runner + results
tests/               offline tests (no network)
scripts/             check_setup (keys), ask (one question from the terminal)
kb/                  the 9 articles as given
.github/workflows/   CI: lint + tests on every push
pyproject.toml       project, pytest and ruff settings
requirements.txt     runtime dependencies (pinned) · requirements-dev.txt adds test/lint tools
```

## Configuration (.env)
| Name | Default | Meaning |
|---|---|---|
| `OPENAI_API_KEY` | | required |
| `OPENAI_CHAT_MODEL` | `gpt-6-luna` | OpenAI's current low-cost model (the older `gpt-4o-mini` / `gpt-4.1-mini` shut down 14 Jan 2027) |
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | 1536 dimensions |
| `VECTOR_STORE` | `pinecone` | or `local` |
| `PINECONE_API_KEY` / `PINECONE_INDEX` | / `vectra-kb` | serverless index, created automatically (aws us-east-1) |
| `ALLOWED_STATUSES` | `current` | which article statuses are loaded and searched |
| `TOP_K` / `MIN_SCORE` | `5` / `0.30` | chunks retrieved / similarity needed before asking the LLM |
| `ESCALATION_DOC_ID` | `KB-003` | P1 policy article |
| `APP_API_KEY` | empty | if set, `POST /answer` needs header `X-API-Key` |
