"""The review operations, in one place: used by the FastAPI service (api/main.py) and, in local mode, by the
Streamlit app (ui/backend.py). Both call the same functions, so the API and the app can't behave differently.

    list_reviews        recent reviews (the sidebar)
    start_review        save the uploaded files, record the run, queue the first step
    review_state        where a review is: its saved state, the interrupt it waits at, its queued job
    submit_review       the assessor's ratings: applied at once, or held for a lead (role-aware approval)
    decide_pending      a lead approves or rejects held ratings
    resume / retry      answer another interrupt / retry a failed step

Nothing here waits for a review: steps are queued (agent/review_jobs.py) and a worker runs them.
"""

import uuid
from functools import lru_cache

from agent import review_jobs
from components import request_context
from components.auth import User, analytics_scope, can_see_client, overrides_needing_lead
from config import BASE_DIR, UPLOAD_DIR
from storage import pg_records as records


@lru_cache(maxsize=1)
def _graph():
    """The graph, only to READ a review's state (the worker runs it). Building it doesn't load Docling."""
    from agent.graph import build_graph
    from storage.postgres_store import get_checkpointer, get_store

    return build_graph(get_checkpointer(), get_store())


def list_reviews(limit: int = 20) -> list[dict]:
    return records.list_runs(limit)


def clients_for(user: User) -> list[dict]:
    """The clients this user may start a review for (all of them for a lead): [{"client_id", "name"}]."""
    scope = analytics_scope(user)
    return [c for c in records.list_clients() if can_see_client(scope, c["client_id"])]


def start_review(files: list[tuple[str, bytes]], user: User | None = None, source: str = "app",
                 client_id: str | None = None) -> str:
    """files: [(file name, content)]. Returns the new review's thread_id; the first step is queued.
    client_id: whose evidence this is. With a user it must be one of their clients (PermissionError otherwise);
    analytics shows the review only to users assigned to that client (docker/analytics.sql)."""
    if not files:
        raise ValueError("No files")
    if user is not None:
        if not client_id:
            raise ValueError("Choose the client this evidence belongs to")
        if client_id not in {c["client_id"] for c in clients_for(user)}:
            raise PermissionError(f"You can't start a review for client {client_id!r}")
    thread_id = str(uuid.uuid4())  # one review = one thread
    UPLOAD_DIR.mkdir(exist_ok=True)
    saved = []
    for name, content in files:
        safe_name = name.replace("/", "_").replace("\\", "_")  # a file name can't point outside uploads/
        path = UPLOAD_DIR / f"{thread_id[:8]}_{safe_name}"
        path.write_bytes(content)
        # Relative to the project ("uploads/..."), so a worker container finds the same file under its /app
        saved.append({"path": path.relative_to(BASE_DIR).as_posix(), "name": safe_name})
    package_name = " + ".join(f["name"] for f in saved)
    records.start_run(thread_id, package_name, source=source, client_id=client_id)
    # The request that started the review only now has a review id: link them, so the trail starts here
    request_context.attach_thread(thread_id)
    review_jobs.enqueue(thread_id, "start", {"files": saved, "file_name": package_name})
    return thread_id


def review_state(thread_id: str) -> dict:
    """{"file_name", "values", "pending": [interrupt payloads], "job": queued job status or None,
        "pending_review": ratings waiting for a lead, or None}."""
    from components.tracing import run_config

    snapshot = _graph().get_state(run_config(thread_id, source="app"))
    try:
        job = review_jobs.job_status(thread_id)
    except Exception:  # noqa: BLE001  (Redis down: still show the saved state)
        job = None
    run = records.get_run(thread_id) or {}
    return {"file_name": snapshot.values.get("file_name") or run.get("file_name") or "Review",
            "values": snapshot.values,
            "pending": [i.value for task in snapshot.tasks for i in task.interrupts],
            "job": job,
            "pending_review": run.get("pending_review")}


def submit_review(thread_id: str, ratings: list[dict], user: User) -> dict:
    """The assessor review. Each rating is stamped with who gave it. If an ASSESSOR turns a "fail" into a
    "pass", the whole review is held (pending_review) until a lead decides: a pass clears a finding for the
    client, so it needs a second person. Returns {"status": "queued" | "awaiting_lead", "needs_lead": [...]}"""
    stamped = [{**r, "decided_by": user.name, "decided_role": user.role} for r in ratings]
    state = review_state(thread_id)
    results = state["pending"][0]["results"] if state["pending"] else []
    needs_lead = overrides_needing_lead(stamped, results)
    if needs_lead and not user.is_lead:
        records.update_run(thread_id, status="awaiting lead approval",
                           pending_review={"ratings": stamped, "needs_lead": needs_lead, "submitted_by": user.name})
        return {"status": "awaiting_lead", "needs_lead": needs_lead}
    if needs_lead:  # a lead's own override: approved by themselves
        stamped = [{**r, "approved_by": user.name} if r["precheck_id"] in needs_lead else r for r in stamped]
    review_jobs.enqueue(thread_id, "resume", stamped)
    return {"status": "queued", "needs_lead": needs_lead}


def decide_pending(thread_id: str, approve: bool, user: User) -> dict:
    """A lead approves (the held ratings go through as they are) or rejects (the fail -> pass overrides are
    dropped, so the agent's "fail" stands; the other ratings go through)."""
    if not user.is_lead:
        raise PermissionError("Only a lead assessor can approve or reject held ratings")
    run = records.get_run(thread_id) or {}
    pending = run.get("pending_review")
    if not pending:
        raise ValueError("Nothing is waiting for a lead in this review")
    held = set(pending["needs_lead"])
    if approve:
        ratings = [{**r, "approved_by": user.name} if r["precheck_id"] in held else r for r in pending["ratings"]]
    else:
        ratings = [r for r in pending["ratings"] if r["precheck_id"] not in held]
    records.update_run(thread_id, pending_review=None, status="awaiting review")
    review_jobs.enqueue(thread_id, "resume", ratings)
    return {"status": "queued", "approved": approve, "decided_by": user.name}


def resume(thread_id: str, payload) -> None:
    """Answers an interrupt other than the assessor review (document type, report request)."""
    review_jobs.enqueue(thread_id, "resume", payload)


def retry(thread_id: str) -> None:
    review_jobs.retry(thread_id)


def review_trail(thread_id: str) -> dict:
    """Everything that happened to one review, for debugging (leads only, enforced by the callers):
        events    every request, worker attempt, LLM call and guardrail decision, oldest first
                  (storage/pg_records.review_trail), all carrying their request_id
        usage     tokens per model, with cost where the model has a price (the review_usage view)
        langfuse  a link to the review's Langfuse session (prompts and outputs), or None when tracing is off
    Why both this and Langfuse: Langfuse shows what the LLM was asked and said; this shows the hops around it
    (the API, the queue, retries) that Langfuse never sees, and it is kept in our own database."""
    from components.tracing import session_url

    return {"events": records.review_trail(thread_id), "usage": records.review_usage(thread_id),
            "langfuse": session_url(thread_id)}
