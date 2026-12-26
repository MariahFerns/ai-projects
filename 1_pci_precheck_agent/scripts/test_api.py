r"""Tests the review API (api/main.py), the sign-in tokens and the role rules (components/auth.py,
agent/review_service.py), and the client memory's key (agent/memory.py). No LLM calls: a submitted review is checked in the queue, then removed.

    .venv\Scripts\python scripts\test_api.py

Needs Postgres and Redis running, and the signing keys (scripts\mcp_tokens.py keys). Uses FastAPI's TestClient,
so no server has to be started. Exit code 1 if any check fails.
"""

import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from agent import review_jobs, review_service  # noqa: E402
from api.main import app  # noqa: E402
from components.auth import APP_AUDIENCE, ISSUER, ROLES, User  # noqa: E402
from config import BASE_DIR, SAMPLES_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402

PRIVATE_KEY = ROOT / "secrets" / "mcp" / "private_key.pem"
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def token(sub: str, role: str | None = "assessor", audience: str = APP_AUDIENCE, expires_in: int = 600,
          clients: list[str] | None = None) -> str:
    now = int(time.time())
    claims = {"sub": sub, "iss": ISSUER, "aud": audience, "iat": now, "exp": now + expires_in,
              "scope": " ".join(ROLES[role]) if role else "precheck:read", "jti": str(uuid.uuid4()),
              "clients": clients or []}
    return jwt.encode(claims, PRIVATE_KEY.read_bytes(), algorithm="RS256")


def http_checks(client: TestClient) -> None:
    print("HTTP and auth")
    r = client.get("/health")
    check("/health without a token: Postgres and Redis ok", r.status_code == 200 and r.json() == {"postgres": "ok", "redis": "ok"},
          str(r.json()))
    check("/reviews without a token: 401", client.get("/reviews").status_code == 401)
    bad = {"Authorization": f"Bearer {token('mallory', audience='pci-precheck-mcp')}"}
    check("an MCP token (other audience) is refused: 401", client.get("/reviews", headers=bad).status_code == 401)
    expired = {"Authorization": f"Bearer {token('bob', expires_in=-60)}"}
    check("an expired token: 401", client.get("/reviews", headers=expired).status_code == 401)
    no_role = {"Authorization": f"Bearer {token('eve', role=None)}"}
    check("a token without an app role: 401", client.get("/reviews", headers=no_role).status_code == 401)
    assessor = {"Authorization": f"Bearer {token('bob@example.com', clients=['bluepeak'])}"}
    lead = {"Authorization": f"Bearer {token('alice@example.com', role='lead')}"}
    me = client.get("/me", headers=assessor).json()
    check("/me: assessor, with their clients",
          me == {"name": "bob@example.com", "role": "assessor", "clients": ["bluepeak"]}, str(me))
    me = client.get("/me", headers=lead).json()
    check("/me: lead, all clients (null)", me["role"] == "lead_assessor" and me["clients"] is None, str(me))
    check("GET /reviews lists reviews", isinstance(client.get("/reviews", headers=assessor).json(), list))
    own = [c["client_id"] for c in client.get("/clients", headers=assessor).json()]
    every = [c["client_id"] for c in client.get("/clients", headers=lead).json()]
    check("GET /clients: an assessor gets only theirs, a lead all",
          own == ["bluepeak"] and {"bluepeak", "harbourline"} <= set(every), f"{own} / {every}")
    r = client.post("/reviews", headers=assessor, data={"client_id": "bluepeak"},
                    files=[("files", ("notes.txt", b"hello"))])
    check("upload of a .txt: 415", r.status_code == 415)
    sample = SAMPLES_DIR / "isp_clean.docx"
    r = client.post("/reviews", headers=assessor, files=[("files", (sample.name, sample.read_bytes()))])
    check("POST /reviews without a client: 422", r.status_code == 422, str(r.status_code))
    r = client.post("/reviews", headers=assessor, data={"client_id": "harbourline"},
                    files=[("files", (sample.name, sample.read_bytes()))])
    check("POST /reviews for a client not in the token: 403", r.status_code == 403, str(r.status_code))
    r = client.post("/reviews/x/lead-decision", headers=assessor, json={"approve": True})
    check("lead decision by an assessor: 403", r.status_code == 403)

    print("\nSubmit a review (queued, not run)")
    # A test queue no worker reads: with a worker running, the real queue's worker took the job, then failed
    # when the test removed the upload (seen in the worker's log). Here the job stays queued until it's deleted.
    from rq import Queue
    test_queue = Queue("api-test", connection=review_jobs.redis_connection())
    original_queue = review_jobs.get_queue
    review_jobs.get_queue = lambda: test_queue
    r = client.post("/reviews", headers=assessor, data={"client_id": "bluepeak"},
                    files=[("files", (sample.name, sample.read_bytes()))])
    thread_id = r.json().get("thread_id") if r.status_code == 202 else None
    check("POST /reviews: 202 Accepted with a thread_id", bool(thread_id), str(r.json()))
    if not thread_id:
        review_jobs.get_queue = original_queue
    if thread_id:
        try:
            state = client.get(f"/reviews/{thread_id}", headers=assessor).json()
            check("GET /reviews/{id}: its first step is queued", (state.get("job") or {}).get("status") in ("queued", "started"),
                  str(state.get("job"))[:80])
            run = records.get_run(thread_id) or {}
            check("the run is recorded with the file name and the client",
                  (run.get("file_name"), run.get("client_id")) == (sample.name, "bluepeak"),
                  f"{run.get('file_name')}, {run.get('client_id')}")
            again = client.post(f"/reviews/{thread_id}/resume", headers=assessor, json={"skip": True})
            check("a second step while one is queued: 409", again.status_code == 409)
        finally:  # remove the queued job, the run and the upload: this test never runs a review
            review_jobs.get_queue = original_queue
            test_queue.empty()
            job = review_jobs._current_job(thread_id)
            if job is not None:
                job.cancel()
                job.delete()
            review_jobs.redis_connection().delete(review_jobs.JOB_POINTER.format(thread_id=thread_id))
            records._execute("DELETE FROM runs WHERE thread_id = %s", (thread_id,))
            for f in (BASE_DIR / "uploads").glob(f"{thread_id[:8]}_*"):
                f.unlink()

    print("\nPrometheus")
    body = client.get("/metrics").text
    check("/metrics has the API request counter and the queue depth",
          "api_requests_total" in body and "review_queue_depth" in body)


def role_checks() -> None:
    """The role rules, with the review state and the queue replaced (no worker, no LLM)."""
    print("\nRole-aware approval (agent/review_service.py)")
    results = [{"precheck_id": "ISP-02", "verdict": "fail", "reason": "No review cycle."},
               {"precheck_id": "ISP-01", "verdict": "pass", "reason": "Published."}]
    ratings = [{"precheck_id": "ISP-02", "rating": "down", "correct_verdict": "pass", "reason": "Section 5 says yearly."},
               {"precheck_id": "ISP-01", "rating": "up"}]
    queued = []
    saved = {}
    originals = (review_service.review_state, review_jobs.enqueue, records.update_run, records.get_run)
    review_service.review_state = lambda tid: {"pending": [{"type": "review", "results": results}]}
    review_jobs.enqueue = lambda tid, kind, payload: queued.append((kind, payload))
    records.update_run = lambda tid, **f: saved.update(f)
    records.get_run = lambda tid: {"pending_review": saved.get("pending_review")}
    try:
        out = review_service.submit_review("t1", ratings, User("bob", "assessor"))
        check("an assessor's fail -> pass is held for a lead", out["status"] == "awaiting_lead" and not queued
              and saved.get("status") == "awaiting lead approval", str(out))
        try:
            review_service.decide_pending("t1", True, User("bob", "assessor"))
            check("an assessor can't approve it", False)
        except PermissionError:
            check("an assessor can't approve it", True)
        review_service.decide_pending("t1", True, User("alice", "lead_assessor"))
        kind, sent = queued[-1]
        isp02 = next(r for r in sent if r["precheck_id"] == "ISP-02")
        check("a lead approves: the ratings go on, stamped with who decided and who approved",
              kind == "resume" and isp02["decided_by"] == "bob" and isp02["approved_by"] == "alice"
              and saved.get("pending_review") is None, str(isp02)[:90])
        saved.clear(); queued.clear()
        review_service.submit_review("t2", ratings, User("bob", "assessor"))
        review_service.decide_pending("t2", False, User("alice", "lead_assessor"))
        check("a lead rejects: the override is dropped, the other ratings go on",
              [r["precheck_id"] for r in queued[-1][1]] == ["ISP-01"])
        queued.clear()
        out = review_service.submit_review("t3", ratings, User("alice", "lead_assessor"))
        check("a lead's own override goes straight through (approved by themselves)",
              out["status"] == "queued" and queued[-1][1][0].get("approved_by") == "alice")
        queued.clear()
        review_service.submit_review("t4", [ratings[1]], User("bob", "assessor"))
        check("an assessor's ordinary ratings go straight through", queued and queued[-1][0] == "resume")
    finally:
        review_service.review_state, review_jobs.enqueue, records.update_run, records.get_run = originals


def memory_checks() -> None:
    """Client memory (agent/memory.py) is keyed on the review's trusted client_id, never on the organisation the
    LLM read from the document. A LangGraph InMemoryStore and a stand-in for the runs rows: no database writes."""
    print("\nClient memory: keyed on runs.client_id")
    from langgraph.store.memory import InMemoryStore

    from agent import memory
    runs = {"rev-a1": "bluepeak", "rev-a2": "bluepeak", "rev-b1": "harbourline", "rev-x": None}
    store, real_get_run = InMemoryStore(), records.get_run
    records.get_run = lambda thread_id: {"thread_id": thread_id, "client_id": runs.get(thread_id)}

    def state(org):  # every document claims the same organisation: the key must not care
        return {"classification": {"organisation": org}, "file_name": "isp.pdf", "doc_type": "information_security_policy",
                "summary": {"status": "ready", "final_verdicts": {"ISP-01": "fail"}}, "review": [],
                "checked_results": [{"precheck_id": "ISP-01", "title": "Policy published", "reason": "not shown"}]}

    def cfg(thread_id):
        return {"configurable": {"thread_id": thread_id}}
    try:
        memory.remember_client(state("Bluepeak Payments Ltd"), cfg("rev-a1"), store=store)
        memory.remember_client(state("Bluepeak Payments Ltd"), cfg("rev-b1"), store=store)  # misread / spoofed name
        memory.remember_client(state("Bluepeak Payments Ltd"), cfg("rev-x"), store=store)  # no client: not saved
        got = memory.recall_client_history(state("Bluepeak Payments Ltd"), cfg("rev-a2"), store=store)["client_history"]
        check("a client's next review recalls only its own client's reviews, whatever the documents call themselves",
              [h["thread_id"] for h in got] == ["rev-a1"] and got[0]["client_id"] == "bluepeak", str(got))
        other = memory.recall_client_history(state("Bluepeak Payments Ltd"), cfg("rev-b1"), store=store)["client_history"]
        check("another client with the same organisation name doesn't see it (and its own review isn't recalled)",
              other == [], str(other))
        check("a review without a client (evaluation, tests) recalls nothing and saved nothing",
              memory.recall_client_history(state("Bluepeak Payments Ltd"), cfg("rev-x"), store=store) == {"client_history": []}
              and not [i for ns in store.list_namespaces() for i in store.search(ns) if i.key == "rev-x"])
        records.get_run = lambda thread_id: (_ for _ in ()).throw(RuntimeError("database down"))
        check("the client can't be read: no memory, and the review goes on (no exception)",
              memory.recall_client_history(state("x"), cfg("rev-a2"), store=store) == {"client_history": []})
    finally:
        records.get_run = real_get_run


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if not PRIVATE_KEY.exists():
        sys.exit(r"No signing key: run  .venv\Scripts\python scripts\mcp_tokens.py keys  first")
    with TestClient(app) as client:
        http_checks(client)
    role_checks()
    memory_checks()
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
