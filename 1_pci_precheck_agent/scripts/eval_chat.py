r"""Evaluates the review chat (agent/chat.py) and the assistant (agent/supervisor.py) on golden questions.

scripts/test_chat.py only prints answers; this one grades them. samples/chat_eval/golden.yaml holds each question
with the facts the answer must contain (taken from the samples' own text), the tools that must or must not be
used, and the questions the documents can't answer, where the answer must say so instead of inventing.

Three pass rates:
  answers     the expected facts are there (or "not stated" is said, or the input rail refused)
  tools       a required tool was called and no forbidden one (the chat); the right specialist (the assistant)
  citations   every file, PCI DSS requirement and precheck id the answer cites is in what its tools returned
              (checked in code: an answer can't cite a passage it never retrieved)

    .venv\Scripts\python scripts\eval_chat.py                 both (about 30 LLM calls on 120B)
    .venv\Scripts\python scripts\eval_chat.py --only chat     or --only assistant
    .venv\Scripts\python scripts\eval_chat.py --min 0.8       the level below which it exits 1 (default 0.8)

Needs Postgres and the newest finished review of each sample (run scripts/run_samples.py first). Each chat
question starts from an empty conversation, and the conversations are deleted at the end. Writes
reports/chat_eval.json.
"""

import argparse
import json
import re
import sys
import uuid
from datetime import datetime
from pathlib import Path

import yaml
from langgraph.checkpoint.memory import InMemorySaver

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import chat, supervisor  # noqa: E402
from components import request_context, tracing  # noqa: E402
from components.auth import User  # noqa: E402
from config import BASE_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402

GOLDEN = BASE_DIR / "samples" / "chat_eval" / "golden.yaml"
OUT = BASE_DIR / "reports" / "chat_eval.json"
EVALUATOR = User("eval@example.com", "lead_assessor")  # a lead: analytics sees every client

FILE_RE = re.compile(r"\b[\w.-]+\.(?:pdf|docx|xlsx|csv|png|jpg)\b", re.IGNORECASE)
REQUIREMENT_RE = re.compile(r"(?:PCI DSS|[Rr]equirement)\s*(?:v?4\.0\.1\s*)?(\d{1,2}(?:\.\d{1,2}){1,3})")
CHECK_ID_RE = re.compile(r"\b(?:GEN-[A-Z]+|[A-Z]{2,4}-\d{2})\b")
# GPT-OSS writes no-break hyphens and narrow no-break spaces ("30\u202fdays"), and bold markers: a plain
# substring test missed three right answers on 2026-12-26, so text is normalised before any match
_HYPHENS = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
                          "\u00a0": " ", "\u2007": " ", "\u202f": " ", "\u2009": " ", "*": None})


def has(text: str, phrase: str) -> bool:
    return " ".join(phrase.translate(_HYPHENS).lower().split()) in " ".join(text.translate(_HYPHENS).lower().split())


def answer_ok(case: dict, out: dict) -> tuple[bool, str]:
    answer = (out.get("answer") or "").translate(_HYPHENS)
    if case.get("refused"):
        return bool(out.get("refused")), "refused" if out.get("refused") else "NOT refused"
    if out.get("refused"):
        return False, "refused a real question"
    missing = [p for p in case.get("expect_all", []) if not has(answer, p)]
    anyof = case.get("expect_any", [])
    if missing or (anyof and not any(has(answer, p) for p in anyof)):
        return False, f"missing {missing or anyof}"
    return True, "not stated, as it should" if case.get("not_stated") else "facts present"


def citations_ok(answer: str, context: str) -> tuple[bool, list[str]]:
    """Every file, requirement and check id the answer cites must appear in what its tools returned."""
    answer, context = answer.translate(_HYPHENS), context.translate(_HYPHENS).lower()
    cited = (set(FILE_RE.findall(answer)) | {f"PCI DSS {n}" for n in REQUIREMENT_RE.findall(answer)}
             | set(CHECK_ID_RE.findall(answer)))
    unsupported = sorted(c for c in cited if c.removeprefix("PCI DSS ").lower() not in context)
    return not unsupported, unsupported


def newest_review(sample: str) -> str:
    rows = records._execute("SELECT thread_id FROM runs WHERE file_name = %s AND results IS NOT NULL "
                            "AND jsonb_array_length(results) > 0 ORDER BY created_at DESC LIMIT 1", (sample,))
    if not rows:
        sys.exit(f"No finished review of {sample}. Run scripts/run_samples.py {sample} first.")
    return rows[0]["thread_id"]


def eval_chat(cases: list[dict]) -> list[dict]:
    rows, threads = [], set()
    try:
        for case in cases:
            thread_id = newest_review(case["sample"])
            threads.add(thread_id)
            chat.clear(thread_id)  # each question on its own, so earlier answers can't help
            out = chat.ask(thread_id, case["question"])
            used = [t["name"] for t in out.get("tools", [])]
            a_ok, a_why = answer_ok(case, out)
            if case.get("refused"):
                t_ok, c_ok, unsupported = not used, True, []
            else:
                t_ok = ((not case.get("tools_any") or any(t in used for t in case["tools_any"]))
                        and not any(t in used for t in case.get("tools_none", [])))
                c_ok, unsupported = citations_ok(out.get("answer") or "", out.get("context") or "")
            rows.append({"id": case["id"], "question": case["question"], "answer": out.get("answer"), "tools": used,
                         "answer_ok": a_ok, "answer_why": a_why, "tools_ok": t_ok, "citations_ok": c_ok,
                         "unsupported_citations": unsupported})
            print(f"  {'ok ' if a_ok and t_ok and c_ok else 'XX '} {case['id']:24} answer {'ok' if a_ok else 'NO'} "
                  f"({a_why})  tools {'ok' if t_ok else 'NO'} {used}  citations {'ok' if c_ok else 'NO ' + str(unsupported)}")
    finally:
        for thread_id in threads:
            chat.clear(thread_id)
    return rows


def eval_assistant(cases: list[dict]) -> list[dict]:
    supervisor._graph = supervisor.build_supervisor(InMemorySaver())  # no sessions saved in Postgres
    rows = []
    for case in cases:
        out = supervisor.ask(case["question"], EVALUATOR, f"eval-{uuid.uuid4().hex[:8]}")
        intent = (out.get("route") or {}).get("intent")
        a_ok, a_why = answer_ok(case, out)
        t_ok = case.get("refused") or intent == case.get("route")
        sources = " ".join(out.get("sources") or [])
        # The standard specialist cites requirements: each must be among the passages and graph nodes it read
        c_ok, unsupported = (citations_ok(out.get("answer") or "", sources) if intent == "standard" else (True, []))
        rows.append({"id": case["id"], "question": case["question"], "answer": out.get("answer"), "route": intent,
                     "answer_ok": a_ok, "answer_why": a_why, "tools_ok": bool(t_ok), "citations_ok": c_ok,
                     "unsupported_citations": unsupported})
        print(f"  {'ok ' if a_ok and t_ok and c_ok else 'XX '} {case['id']:24} answer {'ok' if a_ok else 'NO'} "
              f"({a_why})  route {intent} {'ok' if t_ok else 'NO (wanted ' + str(case.get('route')) + ')'}  "
              f"citations {'ok' if c_ok else 'NO ' + str(unsupported)}")
    return rows


def rates(rows: list[dict]) -> dict:
    return {k: sum(r[f"{k}_ok"] for r in rows) / len(rows) for k in ("answer", "tools", "citations")} if rows else {}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Evaluate the review chat and the assistant on golden questions")
    parser.add_argument("--only", choices=["chat", "assistant"])
    parser.add_argument("--min", type=float, default=0.8, help="exit 1 if any pass rate is below this")
    args = parser.parse_args()
    golden = yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))
    results = {}
    with request_context.request("eval_chat", "script", user_name="eval_chat"):
        if args.only in (None, "chat"):
            print(f"Review chat: {len(golden['chat'])} questions")
            results["chat"] = eval_chat(golden["chat"])
        if args.only in (None, "assistant"):
            print(f"\nAssistant: {len(golden['assistant'])} questions")
            results["assistant"] = eval_assistant(golden["assistant"])
    tracing.flush()
    summary = {part: rates(rows) for part, rows in results.items()}
    print()
    low = []
    for part, r in summary.items():
        print(f"{part:10} answers {r['answer']:.0%}  {'tools' if part == 'chat' else 'route'} {r['tools']:.0%}  "
              f"citations {r['citations']:.0%}  ({len(results[part])} questions)")
        low += [f"{part} {k}" for k, v in r.items() if v < args.min]
    OUT.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "min": args.min,
                               "summary": summary, "results": results}, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved {OUT.relative_to(BASE_DIR)}")
    print(f"\n{'All rates at or above ' + format(args.min, '.0%') if not low else 'Below ' + format(args.min, '.0%') + ': ' + ', '.join(low)}")
    sys.exit(1 if low else 0)


if __name__ == "__main__":
    main()
