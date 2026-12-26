r"""The playbook as a wiki (agent/playbook_wiki.py), with no LLM: propose, check, store, decide, apply, purge.

    .venv\Scripts\python scripts\test_playbook_wiki.py

Needs Postgres (the playbook_edits table). The LLM call is replaced by a fake, the learned file by a temporary
one and the vector-store sync by a stub, so nothing real is written or embedded. Test rows use the day
2000-01-01 and are deleted at the end. Exit code 1 if any check fails.
"""

import hashlib
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import agent.llm  # noqa: E402
from agent import playbook_wiki as wiki  # noqa: E402
from components import vector_store  # noqa: E402
from components.auth import User  # noqa: E402
from storage import pg_records as records  # noqa: E402

failures = []
DAY = date(2000, 1, 1)
ASSESSOR, LEAD = User("bob@example.com", "assessor"), User("alice@example.com", "lead_assessor")


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def edit(**changes) -> wiki.PlaybookEdit:
    base = {"kind": "new_pattern", "name": "Approval page in another file", "root_cause": "retrieval_miss",
            "symptoms": "GEN-APPROVAL insufficient while a signed page was uploaded separately",
            "how_to_confirm": "The signed page's chunk is not among the retrieved chunks",
            "fix": "Search each package file for its best chunk", "fix_type": "reword_retrieval_query",
            "feedback_ids": [1], "why": "No known pattern covers approvals in a second file"}
    return wiki.PlaybookEdit(**{**base, **changes})


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    known = wiki.failure_patterns(include_learned=False)
    first = known[0]["id"]

    # 1. Code checks what the LLM proposed
    kept, dropped = wiki.validate([
        edit(),
        edit(kind="extend_pattern", extends="FP-NOT-THERE", name="x"),
        edit(name="bad cause", root_cause="bad_luck"),
        edit(name="empty", symptoms=" "),
        edit(name=known[0]["name"]),
        edit(kind="extend_pattern", extends=first, name="Also in scanned pages"),
        edit(name="extra 1"), edit(name="extra 2"),
    ], known)
    check("validate: an unknown pattern, a cause outside the set, an empty field and a repeated name are dropped",
          len(dropped) == 4 and any("FP-NOT-THERE" in d for d in dropped), "; ".join(dropped))
    check(f"validate: at most {wiki.MAX_EDITS} edits kept, an extension of a known pattern among them",
          len(kept) == wiki.MAX_EDITS and kept[1].extends == first, str([k.name for k in kept]))

    # 2. Proposing: no justified 👎 = no LLM call; otherwise one call, checked by validate
    calls = []
    real_ask = agent.llm.ask_structured

    def fake_ask(schema, prompt, **kwargs):
        calls.append(prompt)
        return wiki.PlaybookProposals(edits=[edit(), edit(kind="extend_pattern", extends="FP-NOT-THERE", name="y")])

    agent.llm.ask_structured = fake_ask
    try:
        analysis = {"feedback_id": 1, "precheck_id": "GEN-APPROVAL", "root_cause": "retrieval_miss",
                    "thumbs_down_justified": "yes", "why_llm_answered": "the page wasn't retrieved",
                    "recommended_fix": {"details": "search each file"}}
        none = wiki.propose(DAY, [{**analysis, "thumbs_down_justified": "no"}])
        check("propose: no justified 👎, no LLM call", none == ([], []) and not calls)
        kept, dropped = wiki.propose(DAY, [analysis])
        check("propose: one call with the known patterns and the analyses; its edits checked in code",
              len(calls) == 1 and first in calls[0] and "GEN-APPROVAL" in calls[0] and len(kept) == 1
              and len(dropped) == 1)
    finally:
        agent.llm.ask_structured = real_ask

    # 3-5. Store, decide, apply (a temporary learned file, a stubbed sync)
    original = hashlib.sha256(wiki.PLAYBOOK_FILE.read_bytes()).hexdigest()
    real_learned, real_sync = wiki.LEARNED_FILE, vector_store.sync_playbook
    synced = []
    with tempfile.TemporaryDirectory() as tmp:
        wiki.LEARNED_FILE = Path(tmp) / "playbook_learned.yaml"
        vector_store.sync_playbook = lambda items: synced.append(items) or {}
        try:
            ids = records.save_playbook_edits(DAY, [edit().model_dump(), edit(name="second").model_dump()])
            again = records.save_playbook_edits(DAY, [edit().model_dump(), edit(name="second").model_dump()])
            check("store: rerunning a day's analysis replaces its undecided edits", len(records.playbook_edits(DAY)) == 2
                  and set(again).isdisjoint(ids))
            try:
                wiki.decide(again[0], True, ASSESSOR)
                refused = False
            except PermissionError:
                refused = True
            check("decide: an assessor can't approve", refused and records.get_playbook_edit(again[0])["status"] == "proposed"
                  and not wiki.LEARNED_FILE.exists())
            row = wiki.decide(again[0], True, LEAD)
            learned = wiki.failure_patterns()
            entry = next((p for p in learned if p["id"] == f"FP-LEARNED-{again[0]}"), None)
            check("decide: a lead approves; the edit is in the learned file with where it came from",
                  row["status"] == "approved" and row["applied_id"] == f"FP-LEARNED-{again[0]}" and entry is not None
                  and entry["learned_on"] == str(DAY) and LEAD.name in entry["approved_by"], str(entry)[:120])
            texts = {e["id"]: e["text"] for e in synced[-1]} if synced else {}
            check("apply: the playbook collection is re-synced with the learned entry, saying it was learned",
                  len(synced) == 1 and "Learned from the thumbs-down analysis" in texts.get(f"FP-LEARNED-{again[0]}", ""))
            wiki.decide(again[1], False, LEAD)
            check("decide: a rejected edit is not applied", records.get_playbook_edit(again[1])["status"] == "rejected"
                  and len(wiki.failure_patterns()) == len(known) + 1 and len(synced) == 1)
            try:
                wiki.decide(again[0], False, LEAD)
                twice = False
            except ValueError:
                twice = True
            check("decide: an edit already decided can't be decided again", twice)
            check("the hand-written playbook is never changed",
                  hashlib.sha256(wiki.PLAYBOOK_FILE.read_bytes()).hexdigest() == original)
            wiki.LEARNED_FILE.write_text("failure_patterns: []\n", encoding="utf-8")  # a person deletes the entry
            check("purge: a deleted learned entry is no longer among the playbook's entries",
                  not any(e["id"].startswith("FP-LEARNED-") for e in wiki.entries()))
        finally:
            wiki.LEARNED_FILE, vector_store.sync_playbook = real_learned, real_sync
            records._execute("DELETE FROM playbook_edits WHERE day = %s", (DAY,))

    # The daily graph runs the proposal step between the summary and the report
    from agent.thumbs_down_analysis import build_day_graph
    edges = {(e.source, e.target) for e in build_day_graph().get_graph().edges}
    check("the daily graph: summarise_day -> propose_playbook_edits -> write_report",
          {("summarise_day", "propose_playbook_edits"), ("propose_playbook_edits", "write_report")} <= edges)

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
