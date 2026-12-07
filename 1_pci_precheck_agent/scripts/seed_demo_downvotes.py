r"""Creates demo thumbs-down (👎) for yesterday, to try the thumbs-down analysis without real assessor data.

The demo 👎 are stored with feedback.source = 'demo': they never become corrections, never become stage 2
training data, and are left out of the app's "👎 by cause" counts. --clean removes them (and their analyses).

Three cases, on reviews of sample documents (a recent review is reused if there is one, otherwise the
sample is run through the agent first, with tracing, so the analysis can read the LLM's exact prompt):
    irp_clean.pdf      GEN-VERSION  assessor: "the version table is there"  (retrieval miss if the agent missed it)
    isp_clean.docx     ISP-01       assessor: "section 4 says it's published" (quote-check case if downgraded)
    isp_outdated.pdf   ISP-02       assessor wrongly claims "reviewed annually": the policy says every three years,
                                    so this 👎 is NOT justified, and the analysis should say so

Run from the project folder:
    .venv\Scripts\python scripts\seed_demo_downvotes.py
    .venv\Scripts\python scripts\seed_demo_downvotes.py --clean
"""

import json
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from config import SAMPLES_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402

DEMO_DOWNVOTES = [
    {"file": "irp_clean.pdf", "precheck_id": "GEN-VERSION", "correct_verdict": "pass", "cause": "wrong_chunks",
     "reason": "The document control table on page 1 gives the version and the owner."},
    {"file": "isp_clean.docx", "precheck_id": "ISP-01", "correct_verdict": "pass", "cause": "wrong_judgement",
     "reason": "Section 4 says the policy is published on the intranet and communicated to all personnel and vendors."},
    {"file": "isp_outdated.pdf", "precheck_id": "ISP-02", "correct_verdict": "pass", "cause": "wrong_judgement",
     "reason": "The policy says it is reviewed annually, so this should pass."},  # wrong on purpose
]


def latest_review(file_name: str) -> str | None:
    """The newest review of this sample from the last two days that has results (reused to save LLM calls)."""
    rows = records._execute(
        "SELECT thread_id FROM runs WHERE file_name = %s AND jsonb_array_length(coalesce(results, '[]'::jsonb)) > 0 "
        "AND created_at > now() - interval '2 days' ORDER BY created_at DESC LIMIT 1", (file_name,))
    return rows[0]["thread_id"] if rows else None


def review_sample(file_name: str) -> str:
    """Runs the sample through the agent (traced, no client memory) and returns its thread_id."""
    from agent.graph import build_graph  # imported here: loads Docling only when a sample has to be run
    from scripts.run_samples import run_one
    from storage.postgres_store import get_checkpointer, get_store

    expected = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))[file_name]
    print(f"  running {file_name} through the agent ...")
    return run_one(build_graph(get_checkpointer(), get_store()), file_name, [file_name], expected)["thread_id"]


def seed() -> None:
    yesterday = datetime.combine(date.today() - timedelta(days=1), datetime.min.time()).replace(
        hour=10, tzinfo=timezone.utc)
    rows = []
    for n, d in enumerate(DEMO_DOWNVOTES):
        thread_id = latest_review(d["file"]) or review_sample(d["file"])
        run = records.get_run(thread_id)
        result = next(r for r in run["results"] if r["precheck_id"] == d["precheck_id"])
        print(f"  {d['file']} {d['precheck_id']}: the agent said {result['verdict']} (review {thread_id})")
        rows.append({
            "source": "demo", "thread_id": thread_id, "file_name": run["file_name"], "doc_type": run["doc_type"],
            "precheck_id": d["precheck_id"], "requirement": result["requirement"], "query": result["retrieval_query"],
            "retrieved": result["retrieved"], "llm_verdict": result["verdict"], "llm_reason": result["reason"],
            "evidence_quote": result.get("evidence_quote") or result.get("unverified_quote") or "",
            "rating": "down", "correct_verdict": d["correct_verdict"], "assessor_reason": d["reason"],
            "cause": d["cause"], "correct_passage": None, "created_at": yesterday + timedelta(minutes=n),
        })
    records.insert_feedback(rows)
    print(f"Seeded {len(rows)} demo 👎 dated {yesterday.date()}. "
          f"Analyse them: .venv\\Scripts\\python scripts\\analyse_feedback.py --date {yesterday.date()}")


def clean() -> None:
    records._execute("DELETE FROM thumbs_down_analyses WHERE feedback_id IN (SELECT id FROM feedback WHERE source = 'demo')")
    records._execute("DELETE FROM feedback WHERE source = 'demo'")
    print("Removed the demo 👎 and their analyses.")


if __name__ == "__main__":
    clean() if "--clean" in sys.argv else seed()
