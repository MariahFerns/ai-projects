r"""Tests the review queue (agent/review_jobs.py) end to end: app -> Redis -> worker container -> Postgres.

Needs Postgres, Redis and ONE worker running:
    docker compose up -d
    docker compose --profile worker up -d --build
    .venv\Scripts\python scripts\test_review_queue.py

What it checks:
    - inline mode (REVIEW_QUEUE=inline) runs the step in this process, without Redis
    - a review is queued, picked up by the worker and paused at its first interrupt; answering each pause
      (queued again as "resume" jobs) takes it to the end, all from the worker
    - a second step for the same review is refused while one is active
    - with one worker busy, the next review waits in line (position 0 = next)
    - temporary errors are retried automatically (limited, with a delay); a missing file fails at once
    - a failed step can still be retried by hand (the Retry button)
Costs one real review's LLM calls (a small DOCX). Exit code 1 if any check fails.
"""

import shutil
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import review_jobs  # noqa: E402
from config import SAMPLES_DIR, UPLOAD_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402

failures, created = [], []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def new_review(sample: str) -> tuple[str, dict]:
    """Copies a sample into uploads/ the way the app does, and returns (thread_id, the start input)."""
    thread_id = str(uuid.uuid4())
    UPLOAD_DIR.mkdir(exist_ok=True)
    target = UPLOAD_DIR / f"{thread_id[:8]}_{sample}"
    shutil.copy(SAMPLES_DIR / sample, target)
    created.append(target)
    records.start_run(thread_id, sample, source="test")
    return thread_id, {"files": [{"path": f"uploads/{target.name}", "name": sample}], "file_name": sample}


def wait(thread_id: str, until, timeout: float = 900, what: str = "") -> dict | None:
    """Polls job_status until until(status) is true; returns the last status."""
    end = time.time() + timeout
    while time.time() < end:
        status = review_jobs.job_status(thread_id)
        if until(status):
            return status
        time.sleep(1)
    raise TimeoutError(f"timed out waiting for {what or thread_id}")


def pending(thread_id: str) -> tuple[list[dict], dict]:
    """The interrupt payloads the review waits at, and its saved values (read like the app does)."""
    graph = review_jobs._graph()
    from components.tracing import run_config
    snap = graph.get_state(run_config(thread_id, source="test"))
    return [i.value for t in snap.tasks for i in t.interrupts], snap.values


def inline_mode() -> None:
    calls = []
    real_mode, real_run = review_jobs.REVIEW_QUEUE, review_jobs.run_review_job
    review_jobs.REVIEW_QUEUE = "inline"
    review_jobs.run_review_job = lambda *args: calls.append(args)
    try:
        job_id = review_jobs.enqueue("t-inline", "start", {"files": []})
        check("inline mode runs the step in-process, no job id", job_id is None and calls == [("t-inline", "start", {"files": []})])
        check("inline mode: no job status to show", review_jobs.job_status("t-inline") is None)
    finally:
        review_jobs.REVIEW_QUEUE, review_jobs.run_review_job = real_mode, real_run


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    inline_mode()
    review_jobs.redis_connection().ping()
    workers = __import__("rq").Worker.all(queue=review_jobs.get_queue())
    check("a worker is listening on the reviews queue", len(workers) >= 1, f"{len(workers)} worker(s)")

    # 1. A real review through the queue
    a, start = new_review("isp_clean.docx")
    review_jobs.enqueue(a, "start", start)
    first = review_jobs.job_status(a)
    check("queued review shows a status", first is not None and first["status"] in ("queued", "started"), str(first and first["status"]))
    try:
        review_jobs.enqueue(a, "start", start)
        check("a second step for the same review is refused", False)
    except review_jobs.JobActive:
        check("a second step for the same review is refused", True)
    wait(a, lambda s: s is None or s["status"] != "queued", 120, "the worker to pick it up")

    # 2. While the worker is busy, the next review waits in line
    b, start_b = new_review("blank.pdf")  # no text: ends without any LLM call
    review_jobs.enqueue(b, "start", start_b)
    sb = review_jobs.job_status(b)
    if review_jobs.job_status(a) is not None:
        check("next review waits in line while the worker is busy", sb and sb["status"] == "queued" and sb["position"] == 0,
              f"{sb}")
    else:
        print("SKIP  queue position (the first step finished before the second was queued)")

    # 3. The first step ends at an interrupt; answer each pause through the queue until the end
    status = wait(a, lambda s: s is None or s["status"] == "failed", what="the first review step")
    check("first step finished in the worker", status is None, str(status))
    for _ in range(4):
        waiting, values = pending(a)
        if not waiting:
            break
        kind = waiting[0]["type"]
        answer = (waiting[0]["guess"]["doc_type"] if kind == "confirm_doc_type"
                  else {"skip": True} if kind == "report_request" else [])  # [] = submit the review unrated
        review_jobs.enqueue(a, "resume", answer)
        status = wait(a, lambda s: s is None or s["status"] == "failed", what=f"the {kind} step")
        check(f"resume after {kind} ran in the worker", status is None, str(status))
    waiting, values = pending(a)
    check("review reached the end through the queue", not waiting and "summary" in values,
          values.get("summary", {}).get("status", "no summary"))

    wait(b, lambda s: s is None or s["status"] == "failed", 300, "the second review")
    _, values_b = pending(b)
    check("the queued second review ran after the first", values_b.get("summary", {}).get("status") == "unreadable",
          values_b.get("summary", {}).get("status", "no summary"))

    # 4. A permanent error (a missing file): fails at once, without automatic retries
    c = str(uuid.uuid4())
    records.start_run(c, "missing.pdf", source="test")
    review_jobs.enqueue(c, "start", {"files": [{"path": "uploads/does-not-exist.pdf", "name": "missing.pdf"}],
                                     "file_name": "missing.pdf"})
    status = wait(c, lambda s: s is not None and s["status"] == "failed", 300, "the failing step")
    check("a missing file fails at once: no automatic retry", bool(status) and status["permanent"] and status["attempts"] == 1,
          status and f"{status['attempts']} attempt(s): {status['error'][:50]}")
    review_jobs.retry(c)
    status = review_jobs.job_status(c)
    check("the Retry button puts it back on the queue", status is not None and status["status"] in ("queued", "started", "failed"),
          status and status["status"])
    wait(c, lambda s: s is not None and s["status"] == "failed", 300, "the manual retry")

    # 5. Temporary errors: retried automatically (short delays for the test), no click needed
    redis = review_jobs.redis_connection()
    d = f"test-{uuid.uuid4()}"
    review_jobs.submit(d, "agent.review_jobs._flaky_test_job", (f"pci:test-attempts:{d}", 1), "flaky test",
                       retries=2, delays=[3])
    seen = set()
    end = time.time() + 120
    while time.time() < end:
        status = review_jobs.job_status(d)
        seen.add(status["status"] if status else "done")
        if status is None:
            break
        time.sleep(0.5)
    check("a temporary error is retried automatically and then succeeds", "retrying" in seen and "done" in seen
          and int(redis.get(f"pci:test-attempts:{d}")) == 2, f"states seen: {sorted(seen)}")

    e = f"test-{uuid.uuid4()}"
    review_jobs.submit(e, "agent.review_jobs._flaky_test_job", (f"pci:test-attempts:{e}", 99), "always fails",
                       retries=2, delays=[2])
    status = wait(e, lambda s: s is not None and s["status"] == "failed", 120, "the retries to run out")
    check("retries are limited: failed after 1 + 2 attempts", status["attempts"] == 3 and not status["permanent"]
          and int(redis.get(f"pci:test-attempts:{e}")) == 3, f"{status['attempts']} attempts: {status['error'][:50]}")

    f = f"test-{uuid.uuid4()}"
    review_jobs.submit(f, "agent.review_jobs._flaky_test_job", (f"pci:test-attempts:{f}", 0, True), "permanent",
                       retries=2, delays=[2])
    status = wait(f, lambda s: s is not None and s["status"] == "failed", 60, "the permanent error")
    check("a permanent error isn't retried even with retries configured", status["permanent"] and status["attempts"] == 1,
          f"{status['attempts']} attempt(s)")


if __name__ == "__main__":
    try:
        main()
    finally:
        for path in created:  # the copied samples; the runs stay in Postgres with source "test"
            path.unlink(missing_ok=True)
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)
