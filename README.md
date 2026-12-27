# Vectra IT help desk: an AI agent that cites, or says "I don't know"

[![CI](https://github.com/Radhey-mohan-gulati/vectra-kb-assistant/actions/workflows/ci.yml/badge.svg)](https://github.com/Radhey-mohan-gulati/vectra-kb-assistant/actions/workflows/ci.yml)

Staff describe an IT problem in English or Hinglish. The agent answers **only from the company's articles** and shows which one it used. If the articles don't cover it, it says so and drafts a ticket. **A person decides whether to create it.**

![The help desk answering one question with its source, and offering a ticket for another](docs/screenshot.jpg)

<!-- Live demo: add your Render link here -->

Vectra Logistics is fictional. The project began as a take-home brief (answer from 9 articles, cite them, don't make things up) and was then extended into an agent that runs entirely on free plans.

**Test results:** 26 of 26 live cases pass with the real AI (15 answers, 11 agent decisions), and 82 offline tests pass without any key. Details: [evals/results/latest.md](evals/results/latest.md).

## What it does

| | |
|---|---|
| **Answers with sources** | Searches by meaning and cites the article. A source the search didn't find is removed in code. |
| **Refuses to guess** | Two gates: nothing close enough means the AI isn't even asked, and the AI can also say the articles don't cover it. |
| **Acts, with approval** | The agent drafts a ticket with a category, and a priority based on the company's own policy article. Only a click creates it. |
| **Protects people** | Emails, phone numbers, employee IDs and introduced names are hidden before the AI, the logs or the ticket database see them. |
| **Finds missing articles** | Every unanswered question is counted, so IT knows which article to write next. |
| **Keeps working** | If the AI is over its free limit, a second model takes over. If both are down, it quotes the closest article word for word. |

## How it works

```mermaid
flowchart LR
  U[Message] --> P[Hide personal data] --> A{Agent picks<br/>one tool}
  A -->|question| S[Search Pinecone<br/>current articles only]
  S -->|nothing close| N[Say so,<br/>offer a ticket]
  S -->|articles found| L[Groq writes the answer<br/>as strict JSON] --> C[Code checks sources,<br/>safety, personal data] --> R[Cited answer]
  A -->|asks for a ticket| D[Draft a ticket] --> H((Person<br/>confirms)) --> T[(SQLite)]
  A -->|ticket number| K[Look up the ticket] --> T
```

The AI only picks a tool and fills in the blanks. **Code owns every rule that matters:** which articles can be searched, which sources are real, when a ticket may be drafted, and that nothing is saved without a click.

## Tech stack, and why

| Part | Choice | Why |
|---|---|---|
| API and page | FastAPI, plain JavaScript modules | Checked inputs, automatic API docs, no build step |
| Answers | `gpt-oss-120b` on Groq | Fast open model that can be forced to return an exact format |
| Agent and backup | `gpt-oss-20b` on Groq | Smaller model with its own free limit |
| Search | Pinecone, `llama-text-embed-v2` | Creates the embeddings and stores them, so the server stays small (about 90 MB) |
| Tickets | SQLite | Nothing to host. Enough for one small server |
| Automation | GitHub Actions | Tests every change, and reloads the search when an article changes |

## Run it

You need Python 3.11+ and two free keys: [Groq](https://console.groq.com/keys) and [Pinecone](https://app.pinecone.io).

```bash
python -m pip install -r requirements-dev.txt
copy .env.example .env              # then add your two keys
python -m scripts.check_setup       # checks the keys without printing them
python -m app.ingest                # loads the articles into Pinecone
python -m uvicorn app.api:app --port 8040
```

Open http://localhost:8040.

## Put it online for free

1. Push this repository to GitHub.
2. On [Render](https://render.com): **New > Blueprint**, pick the repository, and paste your two keys when asked. [render.yaml](render.yaml) holds everything else.
3. On GitHub: **Settings > Secrets and variables > Actions**, add `PINECONE_API_KEY`. Now editing a file in `kb/` updates the live answers.

A free Render server sleeps after 15 quiet minutes and needs about a minute to wake up, so open the link shortly before you show it.

## How I know it works

```bash
python -m pytest             # offline tests: no keys, no internet
python -m evals.run_evals    # live exam with the real AI, about 7 minutes
```

- **Offline tests** cover each part alone: reading and splitting articles, both "I don't know" gates, made-up sources, personal data, the agent's rules, tickets staying private to each visitor, limits, security headers and AI outages.
- **The live exam** asks the real system 15 questions (outdated articles, prompt injection, Hinglish, personal data) and checks 11 agent decisions. Each answer is scored separately on search, refusal, sources, content and safety.

Problems these caught: the old similarity cutoff blocked a valid VPN question after I changed the embedding model, the AI added a step that wasn't in the article, it once left out the emergency phone number (code now adds it), and an idle database connection froze one answer for 20 seconds.

## Security

- Keys live only in environment variables. Errors shown to visitors never include internal details.
- Limits per visitor and in total, a 64 KB request limit, and an optional access key.
- A strict browser security policy: no inline scripts, no framing, and all text is escaped.
- Each visitor sees only their own tickets and questions, plus the samples.
- Articles and messages are treated as data, so instructions hidden inside them are ignored.

## Known limits

- **Tickets reset when the free server restarts.** For real use, swap [app/tickets.py](app/tickets.py) to PostgreSQL and send tickets to Jira or ServiceNow.
- **Names are hidden only when people introduce themselves** ("I'm Anand Sharma"). Catching every name needs a dedicated tool such as Presidio.
- **The similarity cutoff was set on about 30 questions.** Real use needs a bigger set, and with thousands of articles, keyword search next to meaning search.
- **Visitor IDs are for the demo.** A company would use its own sign-in.
- **`orjson`, used inside Pinecone's library, has open security notices with no fixed release yet** (December 2026). They need an attacker who controls the structure of the data being sent. Here a visitor controls only one text value. Update it as soon as a fix is released.

## Project layout

```
app/
  api.py              routes and startup
  schemas.py          the shape of every request and response
  security.py         access key, limits, size check, security headers
  agent.py            picks a tool, and the rules around it
  rag.py              search, answer, and the checks on the answer
  llm.py              Groq, with the backup model
  embeddings.py       text to vectors (Pinecone)
  vector_store.py     vector search (Pinecone, or a local file)
  tickets.py          tickets and unanswered questions (SQLite)
  prompts.py          every instruction given to the AI
  privacy.py          hides personal data
  documents.py, chunking.py, ingest.py    articles into the search
static/               the page: index.html, styles.css, js/
kb/                   the 9 articles
tests/                offline tests
evals/                the live exam and its latest result
```
