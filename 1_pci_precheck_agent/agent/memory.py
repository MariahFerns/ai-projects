"""Client history: long-term memory across reviews, in LangGraph's store (Postgres by default).

The agent asks "has this client submitted this kind of evidence before, and what failed?". Each finished review is saved under its
client's namespace; the next review of the same client recalls it and tells each precheck what failed last time.

The client is the trusted runs.client_id, chosen when the review was started (the upload form, POST /reviews, from the
clients on the user's token), not the organisation the LLM read from the document. Until 2026-12-19 the key was that
organisation name: text from the upload, so a misread or a document naming another company could mix two clients'
histories, and one client could plant "history" for another. A review without a client (evaluation and test runs:
run_samples.py starts its runs with no client) neither recalls nor saves anything.

Namespace ("clients", <client_id>), key = thread_id, value:
    {thread_id, file_name, doc_type, organisation, reviewed_at, status,
     failed: [{precheck_id, title, final_verdict, reason}], passed: [precheck_id, ...]}
Verdicts are the final ones: an assessor's 👎 correction wins over the agent's answer.
"""

import logging
from datetime import datetime, timezone

from langchain_core.runnables import RunnableConfig
from langgraph.store.base import BaseStore

from agent.state import PrecheckState
from config import CLIENT_HISTORY_LIMIT
from storage import pg_records as records

log = logging.getLogger(__name__)

# The store is organised like folders: a namespace (tuple) + a key. All client memory lives under
# ("clients", <client_id>); each review is one item in that "folder", keyed by its thread_id.
NAMESPACE = "clients"


def client_of(config: RunnableConfig) -> str | None:
    """The review's client_id, from its runs row (set by review_service.start_review, never from the document).
    None when there is no row or no client, or the database can't be read: then there's no memory, never a guess."""
    try:
        run = records.get_run(config["configurable"]["thread_id"])
    except Exception as e:  # noqa: BLE001  (no database, e.g. a test graph: no memory, the review still runs)
        log.warning("client memory skipped, the review's client couldn't be read: %s", e)
        return None
    return (run or {}).get("client_id") or None


def recall_client_history(state: PrecheckState, config: RunnableConfig, *, store: BaseStore) -> dict:
    """Parallel branch: earlier reviews of this client, newest first.

    `*, store: BaseStore`: a node that declares a `store` parameter gets LangGraph's store injected
    (the one passed to compile() in graph.py). The `*` makes it keyword-only, which LangGraph requires."""
    key = client_of(config)
    if not key:  # no client on this review (an evaluation or test run): nothing to look up
        return {"client_history": []}
    thread_id = config["configurable"]["thread_id"]
    # Every item saved for this client; skip this review itself (it may be there if it is resumed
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
    """After the summary: save this review under its client. Automated runs pass remember=False."""
    # Skip when: a script asked not to remember (run_samples.py, test_report.py), no checks were run
    # (unreadable / unsupported document), or the review has no client
    if config["configurable"].get("remember") is False or "final_verdicts" not in state["summary"]:
        return {}
    key = client_of(config)
    if not key:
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
        "client_id": key,
        "organisation": state["classification"].get("organisation"),  # what the document said: shown, never a key
        "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "status": state["summary"]["status"],
        "failed": failed,
        "passed": [pid for pid, v in final.items() if v == "pass"],
    })
    return {}  # changes nothing in the state; it only writes to the store
