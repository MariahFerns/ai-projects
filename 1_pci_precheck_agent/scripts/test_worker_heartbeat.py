r"""Tests the worker's job heartbeat (agent/worker.MetricsWorker): a review step running on a worker that dies
must count as abandoned, and be retried by another worker, within about 2 minutes, not after the 30-minute
job timeout.

Needs Redis (docker compose up -d). No LLM, no Postgres:
    .venv\Scripts\python scripts\test_worker_heartbeat.py

How: the worker's real execute_job runs one job of a throwaway queue, with the job's body replaced by a few
seconds' wait (RQ enforces the job timeout with Unix signals, so a real job can't run on Windows). While it
waits, the test reads the job's "in progress" mark in Redis (the StartedJobRegistry score: the time after which
the job counts as abandoned). Killing a worker and seeing the job retried is RQ's own behaviour; it was tested in
Kubernetes (TESTING, Kubernetes rows).
"""

import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from redis import Redis  # noqa: E402
from rq import Queue  # noqa: E402
from rq.registry import StartedJobRegistry  # noqa: E402

from agent.worker import MetricsWorker  # noqa: E402
from config import REDIS_URL, REVIEW_JOB_TIMEOUT  # noqa: E402

INTERVAL = 2  # job_monitoring_interval for the test (30 s in the real worker): beats every 2 s, mark = 2 + 60 s
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def main() -> None:
    conn = Redis.from_url(REDIS_URL)
    conn.ping()
    queue = Queue(f"test-heartbeat-{uuid.uuid4().hex[:8]}", connection=conn)
    registry = StartedJobRegistry(queue=queue)
    worker = MetricsWorker([queue], connection=conn, job_monitoring_interval=INTERVAL)
    worker.register_birth()  # as `rq worker` does on start
    job =queue.enqueue("time.sleep", 0, job_timeout=REVIEW_JOB_TIMEOUT)
    seen = []  # (seconds into the job, seconds until the mark expires)

    def fake_perform_job(job, queue):  # stands in for the step: wait, and read the mark while waiting
        start = time.time()
        while time.time() - start < 3 * INTERVAL + 1:
            scores = conn.zrange(registry.key, 0, -1, withscores=True)
            if scores:
                seen.append((time.time() - start, scores[0][1] - time.time()))
            time.sleep(0.5)
        return True

    worker.perform_job = fake_perform_job
    try:
        worker.execute_job(job, queue)
    finally:
        for key in conn.scan_iter(f"*{queue.name}*"):
            conn.delete(key)
        job.delete()
        worker.register_death()

    first_left = seen[0][1] if seen else None
    check("a running job is marked in progress", bool(seen), f"{len(seen)} readings")
    check("the mark lasts about the heartbeat window, not the job timeout",
          first_left is not None and first_left <= INTERVAL + 60 + 2,
          f"{first_left:.0f} s left at the start (SimpleWorker's own: {REVIEW_JOB_TIMEOUT + 60} s)" if seen else "")
    late = [left for t, left in seen if t > 2 * INTERVAL + 0.5]
    check("the heartbeat keeps extending it while the job runs",
          bool(late) and min(late) >= first_left - INTERVAL - 1,
          f"{min(late):.0f} s left after {seen[-1][0]:.0f} s (without beats: ~{first_left - seen[-1][0]:.0f})" if late else "")
    beating = [t.name for t in __import__("threading").enumerate() if t.name.startswith("heartbeat-")]
    check("the heartbeat thread stops when the job ends", not beating, ", ".join(beating))
    # An idle worker runs maintenance (which retries a dead worker's job) only between waits on Redis:
    # RQ's own wait is worker_ttl - 15 = 405 s, which made the 2026-12-26 retest's retry take 8 minutes
    check("an idle worker waits at most 30 s on Redis between maintenance passes",
          worker.dequeue_timeout == 30 and worker.worker_ttl >= 420,
          f"dequeue_timeout {worker.dequeue_timeout} s, worker_ttl {worker.worker_ttl} s (RQ's wait would be "
          f"{worker.worker_ttl - 15} s)")
    print("\nAll checks passed" if not failures else f"\n{len(failures)} check(s) failed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
