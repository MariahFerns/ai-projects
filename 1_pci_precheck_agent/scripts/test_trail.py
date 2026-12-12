r"""Tests the request trail and the per-review token history (components/request_context.py, LlmCallLog in
components/metrics.py, the tables requests / job_attempts / llm_calls in docker/init.sql, review_trail).

    .venv\Scripts\python scripts\test_trail.py

No LLM calls: LLM calls are fed to the logger directly, and the worker step runs a stand-in graph. The queued
job goes to a test queue no worker listens to, so nothing is ever run. Needs Postgres, Redis and the signing keys.
Everything it writes is removed at the end. Exit code 1 if any check fails.
"""

import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import jwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from langchain_core.messages import AIMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, LLMResult  # noqa: E402
from rq import Queue  # noqa: E402

from agent import review_jobs  # noqa: E402
from components import request_context  # noqa: E402
from components.auth import APP_AUDIENCE, ISSUER, ROLES  # noqa: E402
from components.metrics import LlmCallLog  # noqa: E402
from config import BASE_DIR, SAMPLES_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402

PRIVATE_KEY = ROOT / "secrets" / "mcp" / "private_key.pem"
failures, threads = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def token(sub: str, role: str) -> str:
    now = int(time.time())
    claims = {"sub": sub, "iss": ISSUER, "aud": APP_AUDIENCE, "iat": now, "exp": now + 600,
              "scope": " ".join(ROLES[role]), "jti": str(uuid.uuid4()), "clients": ["bluepeak"]}
    return jwt.encode(claims, PRIVATE_KEY.read_bytes(), algorithm="RS256")


def fake_call(log: LlmCallLog, node: str, model: str, tokens_in: int, tokens_out: int, error: Exception | None = None):
    """What LangChain does around one LLM call: start, then end (with Groq's token_usage) or error. Shaped like
    ChatGroq's real callbacks: the model only in metadata["ls_model_name"], not in invocation_params."""
    run = uuid.uuid4()
    log.on_chat_model_start({"name": "ChatGroq"}, [], run_id=run, invocation_params={"_type": "groq-chat"},
                            metadata={"langgraph_node": node, "ls_model_name": model})
    if error:
        log.on_llm_error(error, run_id=run)
    else:
        log.on_llm_end(LLMResult(generations=[[ChatGeneration(message=AIMessage(content="x"))]],
                                 llm_output={"token_usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out}}),
                       run_id=run)


def calls_and_requests() -> None:
    print("LLM calls and requests")
    tid = f"trail-test-{uuid.uuid4().hex[:6]}"
    threads.append(tid)
    with request_context.request("start", "script", thread_id=tid, user_name="tester") as req:
        log = LlmCallLog(thread_id=tid, request_id=req["request_id"], source="test")
        fake_call(log, "classify_document", "openai/gpt-oss-120b", 1500, 200)
        fake_call(log, "run_precheck", "qwen/qwen3.8-27b", 1000, 250)
        fake_call(log, "run_precheck", "qwen/qwen3.8-27b", 0, 0, error=RuntimeError("rate limit"))
        fake_call(log, "run_precheck", "test/unpriced-model", 400, 40)
    rows = records._execute("SELECT * FROM llm_calls WHERE thread_id = %s ORDER BY id", (tid,))
    check("one llm_calls row per call, with node, model and tokens",
          [(r["node"], r["input_tokens"], r["output_tokens"]) for r in rows]
          == [("classify_document", 1500, 200), ("run_precheck", 1000, 250), ("run_precheck", 0, 0), ("run_precheck", 400, 40)])
    check("a failed call is recorded with its error", rows[2]["outcome"] == "error" and "rate limit" in rows[2]["error"])
    check("every call carries the request id", {r["request_id"] for r in rows} == {req["request_id"]})
    request_row = records._execute("SELECT * FROM requests WHERE request_id = %s", (req["request_id"],))[0]
    check("the request is recorded with who, what and how long",
          request_row["kind"] == "start" and request_row["user_name"] == "tester" and request_row["duration_ms"] is not None)
    usage = {u["model"]: u for u in records.review_usage(tid)}
    qwen, oss, unpriced = usage["qwen/qwen3.8-27b"], usage["openai/gpt-oss-120b"], usage["test/unpriced-model"]
    check("review_usage sums tokens per model (failed calls counted separately)",
          (qwen["calls"], qwen["failed_calls"], qwen["input_tokens"], qwen["output_tokens"]) == (2, 1, 1000, 250))
    check("cost from the price table: 1000 x $0.80/M + 250 x $4.00/M = $0.0018", float(qwen["cost_usd"]) == 0.0018,
          str(qwen["cost_usd"]))
    check("effective $ per million tokens: $0.0018 / 1,250 tokens = $1.44 (list prices $0.80 in, $4.00 out)",
          float(qwen["usd_per_million"]) == 1.44, str(qwen["usd_per_million"]))
    check("GPT-OSS priced too: 1500 x $0.33/M + 200 x $0.71/M = $0.0006, effective $0.3747 per million",
          (float(oss["cost_usd"]), float(oss["usd_per_million"])) == (0.0006, 0.3747),
          f'{oss["cost_usd"]}, {oss["usd_per_million"]}')
    check("a model without a price has no cost (not zero)",
          unpriced["cost_usd"] is None and unpriced["usd_per_million"] is None)

    # A real ChatGroq, pointed at a closed local port: the call fails before reaching Groq (no tokens), but
    # LangChain still runs the real callbacks, so the row shows which model name the real client reports
    from langchain_groq import ChatGroq

    real_log = LlmCallLog(thread_id=tid, request_id=req["request_id"], source="test")
    try:
        ChatGroq(model="openai/gpt-oss-120b", api_key="not-a-key", base_url="http://127.0.0.1:9",
                 max_retries=0, timeout=5).invoke("hi", config={"callbacks": [real_log]})
    except Exception:  # noqa: BLE001  (the connection error is the point)
        pass
    real = records._execute("SELECT model, outcome FROM llm_calls WHERE thread_id = %s ORDER BY id DESC LIMIT 1", (tid,))
    check("a real ChatGroq call is recorded under its model name, not the class name",
          real and (real[0]["model"], real[0]["outcome"]) == ("openai/gpt-oss-120b", "error"), str(real))

    try:
        with request_context.request("retry", "script", thread_id=tid) as failing:
            raise ValueError("boom")
    except ValueError:
        pass
    row = records._execute("SELECT error FROM requests WHERE request_id = %s", (failing["request_id"],))[0]
    check("a request that raises is recorded with its error", "boom" in (row["error"] or ""))


def worker_attempts() -> None:
    print("\nWorker attempts (run_review_job with a stand-in graph)")
    tid = f"trail-test-{uuid.uuid4().hex[:6]}"
    threads.append(tid)
    seen = {}

    class StandInGraph:
        fail = False

        def get_state(self, config):
            return SimpleNamespace(next=(), tasks=())

        def invoke(self, payload, config):
            # what a real node's LLM call would do: the run's own logger records it
            seen["request_id"] = config["metadata"]["request_id"]
            fake_call(next(c for c in config["callbacks"] if isinstance(c, LlmCallLog)), "run_precheck",
                      "openai/gpt-oss-120b", 800, 120)
            if self.fail:
                raise ConnectionError("database restarting")

    graph = StandInGraph()
    original = review_jobs._graph
    review_jobs._graph = lambda: graph
    try:
        request_context.set_request("req-trail-worker", tid)
        review_jobs.run_review_job(tid, "start", {})
        graph.fail = True
        try:
            review_jobs.run_review_job(tid, "resume", [])
        except ConnectionError:
            pass
    finally:
        review_jobs._graph = original
        request_context.set_request(None)
    attempts = records._execute("SELECT * FROM job_attempts WHERE thread_id = %s ORDER BY id", (tid,))
    check("one job_attempts row per attempt, with its outcome",
          [(a["kind"], a["outcome"]) for a in attempts] == [("start", "ok"), ("resume", "error")],
          str([(a["kind"], a["outcome"]) for a in attempts]))
    check("a failed attempt keeps its error", "database restarting" in (attempts[1]["error"] or ""))
    check("the attempt and its LLM calls run under the request id",
          seen.get("request_id") == "req-trail-worker"
          and {r["request_id"] for r in records._execute("SELECT request_id FROM llm_calls WHERE thread_id = %s", (tid,))}
          == {"req-trail-worker"})
    trail = records.review_trail(tid)
    check("review_trail merges attempts and LLM calls, oldest first",
          [e["what"] for e in trail] == ["attempt", "llm_call", "attempt", "llm_call"]
          and all(a["at"] <= b["at"] for a, b in zip(trail, trail[1:])), str([e["what"] for e in trail]))


def api_checks() -> None:
    from api.main import app

    print("\nThe API: request ids in and out, the queued job, the trail endpoint")
    client = TestClient(app)
    assessor = {"Authorization": f"Bearer {token('bob@example.com', 'assessor')}"}
    lead = {"Authorization": f"Bearer {token('alice@example.com', 'lead')}"}
    r = client.get("/reviews", headers=assessor)
    check("every response has an X-Request-ID, even a read", r.headers.get("X-Request-ID", "").startswith("req-"))
    r = client.get("/reviews", headers={**assessor, "X-Request-ID": "req-from-the-caller"})
    check("the caller's own X-Request-ID comes back unchanged", r.headers.get("X-Request-ID") == "req-from-the-caller")
    check("reads are not recorded", not records._execute("SELECT 1 FROM requests WHERE request_id = 'req-from-the-caller'"))

    # The upload is queued on a test queue no worker reads, so it is never run
    test_queue = Queue("trail-test", connection=review_jobs.redis_connection())
    original = review_jobs.get_queue
    review_jobs.get_queue = lambda: test_queue
    request_id = f"req-trail-{uuid.uuid4().hex[:8]}"
    sample = SAMPLES_DIR / "fw_rules_weak.png"
    tid = None
    try:
        r = client.post("/reviews", headers={**assessor, "X-Request-ID": request_id}, data={"client_id": "bluepeak"},
                        files=[("files", (sample.name, sample.read_bytes()))])
        tid = r.json().get("thread_id")
        threads.append(tid)
        row = (records._execute("SELECT * FROM requests WHERE request_id = %s", (request_id,)) or [{}])[0]
        check("POST /reviews is recorded: kind, user, role, status, and the new review's id",
              (row.get("kind"), row.get("user_name"), row.get("role"), row.get("http_status"), row.get("thread_id"))
              == ("start", "bob@example.com", "assessor", 202, tid), str({k: row.get(k) for k in ("kind", "http_status", "thread_id")}))
        job = review_jobs._current_job(tid)
        check("the queued job carries the request id (so the worker runs under it)",
              job is not None and job.meta.get("request_id") == request_id)
        check("GET /reviews/{id}/trail as an assessor: 403", client.get(f"/reviews/{tid}/trail", headers=assessor).status_code == 403)
        trail = client.get(f"/reviews/{tid}/trail", headers=lead)
        body = trail.json() if trail.status_code == 200 else {}
        check("GET /reviews/{id}/trail as a lead: the request is in it",
              any(e["what"] == "request" and e["request_id"] == request_id for e in body.get("events", [])),
              str(trail.status_code))
    finally:
        review_jobs.get_queue = original
        if tid:
            job = review_jobs._current_job(tid)
            if job is not None:
                job.cancel()
                job.delete()
            review_jobs.redis_connection().delete(review_jobs.JOB_POINTER.format(thread_id=tid))
            records._execute("DELETE FROM runs WHERE thread_id = %s", (tid,))
            for f in (BASE_DIR / "uploads").glob(f"{tid[:8]}_*"):
                f.unlink()
        test_queue.empty()


def cleanup() -> None:
    for table, column in (("llm_calls", "thread_id"), ("job_attempts", "thread_id"), ("requests", "thread_id")):
        records._execute(f"DELETE FROM {table} WHERE {column} = ANY(%s)", ([t for t in threads if t],))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        calls_and_requests()
        worker_attempts()
        api_checks()
    finally:
        cleanup()
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
