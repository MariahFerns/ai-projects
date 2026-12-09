r"""Tests how past assessor corrections are picked for a precheck's prompt (agent/nodes._pick_corrections): by
similarity to the evidence the LLM is about to judge, not only by date. No LLM calls.

    .venv\Scripts\python scripts\test_corrections.py

Needs Postgres running. Stores throw-away corrections for the made-up check TEST-CORR (and one feedback row) and
deletes them afterwards. Exit code 1 if a check fails.
"""

import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import nodes  # noqa: E402
from components import vector_store  # noqa: E402
from config import CORRECTIONS_PER_CHECK  # noqa: E402
from storage import pg_records as records  # noqa: E402

CHECK = "TEST-CORR"
failures = []
# What the LLM is about to judge: a terse title-block table, like sat_records.docx
DATE_EXCERPT = [{"text": "Bluepeak Payments Ltd - Training Records 2026\nVersion, Value = 1.3. Document owner, "
                         "Value = HR and Security. Date, Value = 10 January 2026"}]
APPROVER_REASONS = [
    "The approval page names the CFO, who is not management for security policy; the CEO must sign.",
    "Approved by an unnamed 'management team': a named approver is required.",
    "The signature block is empty; an unsigned approval page is not approval.",
    "Approval by the IT manager is not executive management approval.",
    "The approver's name is given but no approval date, so the approval can't be dated.",
    "A draft watermark on the approval page means the document was not formally approved.",
]
DATE_REASON = ("The effective date sits in the title-block table ('Date, Value = 10 January 2026'); a date in "
               "that table counts as the document date, so this passes.")


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def correction(thread_id: str, reason: str, evidence: str, created_at: datetime, llm_verdict: str = "pass",
               correct_verdict: str = "fail") -> dict:
    return {"thread_id": thread_id, "doc_type": "information_security_policy", "precheck_id": CHECK,
            "llm_verdict": llm_verdict, "llm_reason": "The excerpt looks sufficient.",
            "correct_verdict": correct_verdict, "assessor_reason": reason, "cause": "wrong_judgement",
            "evidence": evidence, "created_at": created_at}


def picked_reasons(picked: list[dict]) -> list[str]:
    return [c["assessor_reason"] for c in picked]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    thread = f"corr-test-{uuid.uuid4().hex[:6]}"
    now = datetime.now(timezone.utc)
    # The DATE correction is the OLDEST: by date alone it is pushed out by six newer, unrelated ones
    rows = [correction(thread, DATE_REASON, "Date, Value = 10 January 2026", now - timedelta(days=30),
                       llm_verdict="insufficient", correct_verdict="pass")]
    rows += [correction(thread, reason, "Approved by: ________", now - timedelta(days=6 - n))
             for n, reason in enumerate(APPROVER_REASONS)]
    try:
        records._insert("corrections", records.CORRECTION_COLUMNS, rows)
        pool = records.recent_corrections([CHECK])[CHECK]
        check("the pool holds all 7 corrections, newest first", len(pool) == 7
              and pool[0]["assessor_reason"] == APPROVER_REASONS[-1], str(len(pool)))
        recent = pool[:CORRECTIONS_PER_CHECK]
        check(f"by date alone, the newest {CORRECTIONS_PER_CHECK} leave out the date correction",
              DATE_REASON not in picked_reasons(recent))

        result = vector_store.sync_corrections(records.all_corrections())
        check("the corrections are embedded (LangChain indexing API)", result is not None
              and result["num_added"] + result["num_skipped"] >= 7, str(result))
        # Vector ids are unique across ALL collections, so they must name the backend: with plain content hashes,
        # indexing the fine-tuned model overwrote the base model's vectors (2026-12-07)
        keys = vector_store._record_manager("corrections").list_keys()
        check("indexed ids name the embedding backend, and every record has its vector",
              bool(keys) and all(k.startswith(f"{vector_store.EMBED_BACKEND}:") for k in keys)
              and len(keys) == vector_store._collection_rows("corrections"),
              f"{len(keys)} records, {vector_store._collection_rows('corrections')} vectors")
        ranked = vector_store.search_corrections(CHECK, DATE_EXCERPT[0]["text"], 3)
        check("the similarity search ranks the date correction first for a date excerpt",
              bool(ranked) and ranked[0]["assessor_reason"] == DATE_REASON,
              ranked[0]["assessor_reason"][:50] if ranked else "nothing found")
        picked, how = nodes._pick_corrections(CHECK, pool, DATE_EXCERPT)
        check("by similarity, the date correction is picked for a date excerpt", DATE_REASON in picked_reasons(picked),
              how)
        check("the newest correction is always kept, and first", picked and picked[0]["id"] == pool[0]["id"])
        check(f"exactly {CORRECTIONS_PER_CHECK} picked, no duplicates",
              len(picked) == CORRECTIONS_PER_CHECK and len({c["id"] for c in picked}) == len(picked))
        check("the selection is recorded as 'similar'", how == "similar", how)

        # With no more corrections than fit, all are shown and nothing is embedded (same as before the change)
        def refuse(*args, **kwargs):
            raise AssertionError("search_corrections must not be called")

        real_search, vector_store.search_corrections = vector_store.search_corrections, refuse
        try:
            few, how_few = nodes._pick_corrections(CHECK, pool[:3], DATE_EXCERPT)
            check("3 corrections: all 3 shown, no similarity search", len(few) == 3 and how_few == "recent",
                  how_few)
            vector_store.search_corrections = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("store down"))
            fallback, how_fb = nodes._pick_corrections(CHECK, pool, DATE_EXCERPT)
            check("a failed similarity search falls back to the newest ones",
                  [c["id"] for c in fallback] == [c["id"] for c in recent] and "failed" in how_fb, how_fb)
        finally:
            vector_store.search_corrections = real_search

        nodes.CORRECTIONS_SELECT = "recent"
        try:
            by_date, how_date = nodes._pick_corrections(CHECK, pool, DATE_EXCERPT)
            check("CORRECTIONS_SELECT=recent keeps the old behaviour (newest first)",
                  [c["id"] for c in by_date] == [c["id"] for c in recent] and how_date == "recent")
        finally:
            nodes.CORRECTIONS_SELECT = "similar"

        # save_feedback stores what the correction was about, so later reviews can be matched against it
        records.save_feedback(thread, "test.docx", "information_security_policy",
                              [{"precheck_id": CHECK, "requirement": "General", "retrieval_query": "q",
                                "retrieved": [{"chunk_id": "c000", "text": "Approved by: ________ " * 60}],
                                "verdict": "pass", "reason": "r", "evidence_quote": ""}],
                              [{"precheck_id": CHECK, "rating": "down", "correct_verdict": "fail",
                                "reason": "unsigned", "cause": "wrong_judgement"}])
        saved = records._execute("SELECT evidence FROM corrections WHERE thread_id = %s AND assessor_reason = %s",
                                 (thread, "unsigned"))
        check("save_feedback fills the correction's evidence (top chunk when there's no quote, cut to 600)",
              len(saved) == 1 and saved[0]["evidence"].startswith("Approved by") and len(saved[0]["evidence"]) <= 600,
              str(len(saved[0]["evidence"]) if saved else None))
    finally:
        records._execute("DELETE FROM corrections WHERE thread_id = %s", (thread,))
        records._execute("DELETE FROM feedback WHERE thread_id = %s", (thread,))
        vector_store.sync_corrections(records.all_corrections())
    left = vector_store.search_corrections(CHECK, DATE_EXCERPT[0]["text"], 10)
    check("after deleting the rows and syncing, their vectors are gone", left == [], str(len(left)))
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
