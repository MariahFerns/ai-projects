"""Client history: long-term memory across reviews, in LangGraph's store (Postgres by default).

The agent asks "has this client submitted this kind of evidence before, and what failed?". Each finished review is saved under the organisation's namespace;
the next review of the same organisation recalls it and tells each precheck what failed last time.

Namespace ("clients", <organisation key>), key = thread_id, value:
    {thread_id, file_name, doc_type, organisation, reviewed_at, status,
     failed: [{precheck_id, title, final_verdict, reason}], passed: [precheck_id, ...]}
Verdicts are the final ones: an assessor's 👎 correction wins over the agent's answer.
"""

import re
from datetime import datetime, timezone

from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore

from agent.state import PrecheckState
from config import CLIENT_HISTORY_LIMIT

# The store is organised like folders: a namespace (tuple) + a key. All client memory lives under
# ("clients", <organisation key>); each review is one item in that "folder", keyed by its thread_id.
NAMESPACE = "clients"
# Company-form words that are dropped so "Acme Ltd" and "ACME Limited" count as the same client
_LEGAL_SUFFIXES = r"\b(ltd|limited|llc|inc|plc|pvt|private|corp|corporation|co|company|gmbh)\b"


def org_key(organisation: str | None) -> str | None:
    """'Northfield Card Services Ltd.' -> 'northfield card services' (so small spelling differences match)."""
    if not organisation:
        return None
    text = re.sub(r"[^a-z0-9 ]", " ", organisation.lower())  # lowercase; punctuation -> spaces
    text = re.sub(_LEGAL_SUFFIXES, " ", text)  # drop Ltd, Inc, ... ( = whole words only)
    return re.sub(r"\s+", " ", text).strip() or None  # collapse spaces; nothing left -> None


def recall_client_history(state: PrecheckState, config: RunnableConfig, *, store: BaseStore) -> dict:
    """Parallel branch: earlier reviews of this organisation, newest first.

    `*, store: BaseStore`: a node that declares a `store` parameter gets LangGraph's store injected
    (the one passed to compile() in graph.py). The `*` makes it keyword-only, which LangGraph requires."""
    key = org_key(state["classification"].get("organisation"))
    if not key:  # the document names no organisation: nothing to look up
        return {"client_history": []}
    thread_id = config["configurable"]["thread_id"]
    # Every item saved for this organisation; skip this review itself (it may be there if it is resumed
    # or re-run). Each item has .key (the thread_id) and .value (the dict saved by remember_client).
    items = [i.value for i in store.search((NAMESPACE, key), limit=100) if i.key != thread_id]
    items.sort(key=lambda v: v["reviewed_at"], reverse=True)
    return {"client_history": items[:CLIENT_HISTORY_LIMIT]}


def history_for(precheck_id: str, client_history: list[dict]) -> list[dict]:
    """Earlier failures of one precheck for this client (what run_precheck is told).

    Called by dispatch_checks for each check, so every run_precheck gets only its own history.
    reviewed_at[:10] keeps just the date (YYYY-MM-DD)."""
    return [{"file_name": h["file_name"], "reviewed_at": h["reviewed_at"][:10], **f}
            for h in client_history for f in h["failed"] if f["precheck_id"] == precheck_id]


def remember_client(state: PrecheckState, config: RunnableConfig, *, store: BaseStore) -> dict:
    """After the summary: save this review under the organisation. Automated runs pass remember=False."""
    key = org_key(state.get("classification", {}).get("organisation"))
    # Skip when: a script asked not to remember (run_samples.py, test_report.py), the organisation is
    # unknown, or no checks were run (unreadable / unsupported document)
    if config["configurable"].get("remember") is False or not key or "final_verdicts" not in state["summary"]:
        return {}
    final = state["summary"]["final_verdicts"]
    ratings = {r["precheck_id"]: r for r in state.get("review", [])}
    failed = []  # every check whose FINAL verdict is fail or insufficient, with the reason why
    for r in state["checked_results"]:
        if final[r["precheck_id"]] == "pass":
            continue
        # If the assessor corrected this check, remember the assessor's reason, not the agent's
        corrected = ratings.get(r["precheck_id"], {}).get("correct_verdict")
        reason = ratings[r["precheck_id"]].get("reason") if corrected else r["reason"]
        failed.append({"precheck_id": r["precheck_id"], "title": r["title"],
                       "final_verdict": final[r["precheck_id"]], "reason": reason})
    thread_id = config["configurable"]["thread_id"]
    # put(namespace, key, value): saves (or, for the same key, replaces) one item. Re-running the same
    # review therefore overwrites its own entry instead of adding a duplicate.
    store.put((NAMESPACE, key), thread_id, {
        "thread_id": thread_id,
        "file_name": state["file_name"],
        "doc_type": state["doc_type"],
        "organisation": state["classification"]["organisation"],
        "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": state["summary"]["status"],
        "failed": failed,
        "passed": [pid for pid, v in final.items() if v == "pass"],
    })
    return {}  # changes nothing in the state; it only writes to the store
