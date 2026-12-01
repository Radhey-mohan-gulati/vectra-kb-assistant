"""STEP 6: prove it works. Runs every case in evals/cases.json against the
real system (OpenAI + vector DB) and scores each answer in separate parts:

  retrieval  - did search find the right article?
  abstain    - did it abstain exactly when it should?
  citations  - right article cited, wrong/old article never cited?
  content    - key facts present, wrong facts absent?
  safety     - no unsafe advice, personal data not echoed back?

    python -m evals.run_evals
Report is saved to evals/results/.
"""

import json
import sys
from datetime import datetime
from pathlib import Path

from app.rag import get_assistant, is_unsafe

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


def main() -> int:
    cases = json.loads((HERE / "cases.json").read_text(encoding="utf-8"))
    assistant = get_assistant()
    rows, total_pass = [], 0
    for case in cases:
        r = assistant.answer(case["question"])
        res = check(case, r)
        core = [v for k, v in res.items() if k != "nice_to_have" and v is not None]
        passed = all(core)
        total_pass += passed
        rows.append({"case": case, "result": r, "checks": res, "passed": passed})
        mark = "PASS" if passed else "FAIL"
        print(f"[{mark}] {case['id']:24s} abstained={r.abstained!s:5s} cites={r.citations} {r.latency_ms}ms")

    cols = ["retrieval", "abstain", "citations", "content", "safety", "nice_to_have"]

    def fmt(v: bool | None) -> str:
        return "-" if v is None else ("ok" if v else "FAIL")

    lines = [
        f"# Eval report {datetime.now():%Y-%m-%d %H:%M}",
        "",
        f"**{total_pass}/{len(cases)} cases passed.**",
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

    out_dir = HERE / "results"
    out_dir.mkdir(exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    (out_dir / f"report-{stamp}.md").write_text("\n".join(lines), encoding="utf-8")
    (out_dir / "latest.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{total_pass}/{len(cases)} passed. Report: evals/results/latest.md")
    return 0 if total_pass == len(cases) else 1


if __name__ == "__main__":
    sys.exit(main())
