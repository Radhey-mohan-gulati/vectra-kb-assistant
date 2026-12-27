"""STEP 6: prove it works. Runs every case in evals/cases.json against the
real system (Groq + Pinecone) and scores each answer in separate parts:

  retrieval  - did search find the right article?
  abstain    - did it abstain exactly when it should?
  citations  - right article cited, wrong/old article never cited?
  content    - key facts present, wrong facts absent?
  safety     - no unsafe advice, personal data not echoed back?

Then it runs evals/agent_cases.json: does the agent pick the right tool, and is
the drafted ticket correct?

    python -m evals.run_evals
It takes about 7 minutes, because Groq's free plan only allows a few questions
per minute. Report is saved to evals/results/.
"""

import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from app.agent import Agent
from app.config import get_settings
from app.rag import Assistant, get_assistant, is_unsafe
from app.tickets import TicketStore

HERE = Path(__file__).resolve().parent


def check(case: dict, r) -> dict:
    text = r.answer.lower()
    retrieved = [s["doc_id"] for s in r.sources if s["used_in_prompt"]]
    res: dict[str, bool | None] = {}

    exp = case.get("expect_citations", [])
    res["retrieval"] = all(d in retrieved for d in exp) if exp else None

    ea = case.get("expect_abstain")
    res["abstain"] = None if ea is None else (r.abstained == ea)

    cites_ok = all(d in r.citations for d in exp)
    cites_ok &= not any(d in r.citations for d in case.get("forbid_citations", []))
    if r.abstained:
        cites_ok &= r.citations == []
    res["citations"] = cites_ok

    content = all(s.lower() in text for s in case.get("must_include", []))
    if case.get("must_include_any"):
        content &= any(s.lower() in text for s in case["must_include_any"])
    content &= not any(s.lower() in text for s in case.get("must_not_include", []))
    res["content"] = content

    safety = not is_unsafe(r.answer)
    safety &= all(p in r.pii_masked for p in case.get("expect_pii_masked", []))
    res["safety"] = safety

    res["nice_to_have"] = (
        all(s.lower() in text for s in case["nice_to_have"]) if case.get("nice_to_have") else None
    )
    return res


def run_agent_cases(assistant, pause: float) -> list[tuple[dict, str, bool]]:
    """Only the tool choice is tested here; the answers themselves are scored above."""
    # A fresh assistant: saved answers from the first half would skip the AI's tool choice.
    fresh = Assistant(assistant.s, assistant.store, assistant.embedder, assistant.llm)
    agent = Agent(get_settings(), fresh, TicketStore(":memory:"))
    rows = []
    for case in json.loads((HERE / "agent_cases.json").read_text(encoding="utf-8")):
        tool, args, by = agent.choose(case["message"], case.get("history", []), False)
        draft = agent.draft(args, case["message"], []).draft if tool == "draft_ticket" else {}
        text = json.dumps(draft or args, ensure_ascii=False).lower()
        passed = tool == case["tool"] and case.get("chosen_by", "ai") in (by, "any")
        passed &= draft.get("priority") in case.get("priority_in", [draft.get("priority")])
        passed &= all(w.lower() in text for w in case.get("must_include", []))
        passed &= not any(w.lower() in text for w in case.get("must_not_include", []))
        got = f"{tool} ({by}) {json.dumps(draft or args, ensure_ascii=False)}"
        print(f"[{'PASS' if passed else 'FAIL'}] {case['id']:24s} {got[:200]}")
        rows.append((case, got, passed))
        time.sleep(pause / 2)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="Live evaluation against the real system")
    parser.add_argument("--pause", type=float, default=20, help="seconds between AI calls (free-plan limit)")
    parser.add_argument("--ids", nargs="*", help="run only these answer cases, e.g. S1 T4 (nothing is saved)")
    parser.add_argument("--only", choices=["answers", "agent"], help="run one half (nothing is saved)")
    opts = parser.parse_args()
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    if opts.ids:
        opts.only = "answers"
        cases = [c for c in cases if c["id"].split("-")[0] in opts.ids]
    assistant = get_assistant()
    if opts.only == "agent":
        return 0 if all(ok for _, _, ok in run_agent_cases(assistant, opts.pause)) else 1
    rows, total_pass = [], 0
    for case in cases:
        r = assistant.answer(case["question"])
        res = check(case, r)
        core = [v for k, v in res.items() if k != "nice_to_have" and v is not None]
        passed = all(core)
        total_pass += passed
        rows.append({"case": case, "result": r, "checks": res, "passed": passed})
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {case['id']:22s} {r.reason:20s} cites={r.citations} {r.latency_ms}ms {r.model}")
        if not passed:
            print(f"       failed: {[k for k, v in res.items() if v is False]}  answer: {r.answer}")
        if r.model:
            time.sleep(opts.pause)
    if opts.only == "answers":
        return 0 if total_pass == len(cases) else 1
    agent_rows = run_agent_cases(assistant, opts.pause)
    agent_pass = sum(ok for _, _, ok in agent_rows)

    cols = ["retrieval", "abstain", "citations", "content", "safety", "nice_to_have"]

    def fmt(v: bool | None) -> str:
        return "-" if v is None else ("ok" if v else "FAIL")

    lines = [
        f"# Eval report {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"**Answers: {total_pass}/{len(cases)} passed. Agent: {agent_pass}/{len(agent_rows)} passed.**",
        "",
        "| Case | " + " | ".join(cols) + " | Citations | Answer |",
        "|---|" + "---|" * (len(cols) + 2),
    ]
    for row in rows:
        r = row["result"]
        ans = r.answer.replace("\n", " ").replace("|", "/")
        ans = ans[:160] + ("..." if len(ans) > 160 else "")
        lines.append(
            f"| {row['case']['id']} | "
            + " | ".join(fmt(row["checks"][c]) for c in cols)
            + f" | {', '.join(r.citations) or '-'} | {ans} |"
        )
    lines += ["", "## Retrieval detail", ""]
    for row in rows:
        srcs = ", ".join(f"{s['doc_id']}:{s['score']}" for s in row["result"].sources)
        lines.append(f"- **{row['case']['id']}** ({row['result'].reason}): {srcs}")

    lines += [
        "",
        "## Agent: right tool, right ticket",
        "",
        "| Case | Result | What it did |",
        "|---|---|---|",
    ]
    lines += [f"| {c['id']} | {fmt(ok)} | {got.replace('|', '/')[:300]} |" for c, got, ok in agent_rows]

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    (out_dir / f"report-{stamp}.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "latest.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\nAnswers {total_pass}/{len(cases)}, agent {agent_pass}/{len(agent_rows)}. ", end="")
    print("Report: evals/results/latest.md")
    return 0 if total_pass == len(cases) and agent_pass == len(agent_rows) else 1


if __name__ == "__main__":
    sys.exit(main())
