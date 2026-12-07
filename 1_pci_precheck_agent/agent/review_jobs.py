"""The review queue: the app enqueues review steps, worker containers run them (Redis + RQ).

Why: a review takes minutes (Docling, embeddings, LLM checks). Run inside the user's Streamlit session,
every user's review runs at once in one process: they compete for CPU and for Groq's shared token limit,
everyone slows down, and closing the tab can stop a review. With a queue:
    app ──enqueue──► Redis list "reviews" ──► worker(s), one review step at a time each ──► Postgres
     ▲                                                                                        │
     └──────────────── polls job_status() every few seconds, then draws get_state() ◄─────────┘
- capacity = number of workers (docker compose --profile worker up -d --scale worker=N), so total LLM
  use stays within the rate limit however many users click "Run";
- the user sees "Queued: position 2" / "Running", and the review carries on if they close the tab;
- a failed step can be retried, and continues from the last saved step.

What a "step" is: the graph runs until its next interrupt() (document type confirmation, the assessor
review, the report request) or the end. Starting a review is one job; each answer to an interrupt is
another. Any worker can run any step, because the review's state lives in the Postgres checkpointer,
not in the worker. Redis holds only the queue: losing it loses queued jobs, never review data.

Only plain data goes on the queue (a dict, a list of ratings); the worker builds the LangGraph input
from it. Jobs are referred to by name ("agent.review_jobs.run_review_job"), so the app never imports
the worker's heavy dependencies to enqueue.

REVIEW_QUEUE=inline (config.py) skips Redis and runs the step in the calling process, as before.

Compared with Celery, or FastAPI's BackgroundTasks, and why RQ:
    - BackgroundTasks run inside the web process: a restart or a crash loses the work, nothing limits how many
      run at once, and there are no retries. Fine for sending an email, not for a review that takes minutes.
    - Celery does everything RQ does and much more (brokers, routing, beat, chords), at the cost of more setup
      and moving parts. RQ needs only Redis, gives retries with delays and a scheduler, and its SimpleWorker
      keeps Docling and the embedding model loaded between jobs.
    - The real durability comes from LangGraph's Postgres checkpointer, not the queue: any worker can resume
      any review from its last saved step, so losing Redis loses queued jobs, never review data.
"""

import logging
import time
import uuid
from functools import lru_cache

from components.request_context import current_request_id
from config import REDIS_URL, REVIEW_JOB_RETRIES, REVIEW_JOB_TIMEOUT, REVIEW_QUEUE, REVIEW_RETRY_DELAYS

log = logging.getLogger(__name__)

QUEUE_NAME = "reviews"
JOB_POINTER = "pci:review-job:{thread_id}"  # thread_id -> its current job id, so any session finds it
KEEP_SECONDS = 7 * 24 * 3600  # how long finished/failed jobs (and the pointer) are kept in Redis
ACTIVE = {"queued", "started", "deferred", "scheduled"}

# Automatic retries: a failed step is tried again REVIEW_JOB_RETRIES times, after REVIEW_RETRY_DELAYS
# seconds (RQ's Retry; the worker runs with --with-scheduler to put delayed retries back on the queue).
# Worth it for TEMPORARY errors: the database restarting, a network blip, the LLM API briefly down, a worker
# restarted mid-job. Each retry continues from the last saved step (run_review_job), so nothing is redone.
# PERMANENT errors fail at once: the same file will be missing or unreadable on every attempt, and
# retrying would only waste minutes and LLM tokens. They're recognised by type (and, for a ValueError,
# by our own "Unsupported file type" message: other ValueErrors may well be temporary).
PERMANENT_ERRORS = (FileNotFoundError, IsADirectoryError, PermissionError)
PERMANENT_ERROR_NAMES = {"ConversionError"}  # docling.exceptions.ConversionError: the file can't be read


def is_permanent(exc: BaseException) -> bool:
    return (isinstance(exc, PERMANENT_ERRORS)
            or any(cls.__name__ in PERMANENT_ERROR_NAMES for cls in type(exc).__mro__)
            or (isinstance(exc, ValueError) and str(exc).startswith("Unsupported file type")))


class JobActive(RuntimeError):
    """This review already has a step queued or running."""


# ---------- app side: enqueue and check ----------

@lru_cache(maxsize=1)
def redis_connection():
    from redis import Redis
    return Redis.from_url(REDIS_URL)


def get_queue():
    from rq import Queue
    return Queue(QUEUE_NAME, connection=redis_connection())


def _current_job(thread_id: str):
    """The review's latest job, or None (never queued, or expired from Redis)."""
    from rq.exceptions import NoSuchJobError
    from rq.job import Job
    job_id = redis_connection().get(JOB_POINTER.format(thread_id=thread_id))
    if not job_id:
        return None
    try:
        return Job.fetch(job_id.decode(), connection=redis_connection())
    except NoSuchJobError:
        return None


def enqueue(thread_id: str, kind: str, payload) -> str | None:
    """Queues one review step. kind "start": payload is the graph input ({"files": ..., "file_name": ...});
    kind "resume": payload is the answer to the interrupt the review is waiting at.
    Returns the job id (None in inline mode). Raises JobActive if a step is already queued or running."""
    if REVIEW_QUEUE == "inline":
        run_review_job(thread_id, kind, payload)
        return None
    return submit(thread_id, "agent.review_jobs.run_review_job", (thread_id, kind, payload), f"{kind} review {thread_id}")


def submit(thread_id: str, func: str, args: tuple, description: str,
           retries: int = REVIEW_JOB_RETRIES, delays: list[int] | None = None) -> str:
    """Puts a job for this review on the queue, with automatic retries, and remembers it as the review's
    current job. enqueue() uses it for review steps; the queue test uses it with a test job."""
    from rq import Retry
    job = _current_job(thread_id)
    if job is not None and _status(job) in ACTIVE:
        raise JobActive(f"Review {thread_id} already has a step {_status(job)}")
    delays = REVIEW_RETRY_DELAYS if delays is None else delays
    job = get_queue().enqueue(
        func, *args,
        job_id=f"review-{thread_id}-{uuid.uuid4().hex[:8]}",  # RQ allows letters, digits, - and _
        job_timeout=REVIEW_JOB_TIMEOUT,
        result_ttl=KEEP_SECONDS, failure_ttl=KEEP_SECONDS,
        description=description,
        retry=Retry(max=retries, interval=delays) if retries > 0 else None,
        # max_attempts: for "attempt 2 of 3" in the app. request_id: the request that queued this step
        # (components/request_context.py), so the worker runs it, and every automatic retry, under the same id
        meta={"max_attempts": retries + 1, "request_id": current_request_id()},
    )
    redis_connection().set(JOB_POINTER.format(thread_id=thread_id), job.id, ex=KEEP_SECONDS)
    return job.id


def _status(job) -> str:
    return str(job.get_status()).split(".")[-1].lower()  # JobStatus.QUEUED -> "queued" (enum or string)


def _last_error(job) -> str | None:
    """The error of the job's latest attempt, if that attempt failed: the exception line itself, not
    the notes after it (LangGraph adds "During task with name ...")."""
    if job.meta.get("last_error"):  # recorded by _on_failure, for every attempt
        return job.meta["last_error"]
    result = job.latest_result()
    exc = (getattr(result, "exc_string", None) or "").strip()
    if not exc:
        return None
    lines = [ln.strip() for ln in exc.splitlines() if ln.strip() and not ln.strip().startswith("During task")]
    return lines[-1] if lines else "The review step failed."


def job_status(thread_id: str) -> dict | None:
    """None when nothing is queued, running or failed for this review (draw it from get_state as usual).
    Otherwise a dict with "status":
        queued     waiting for a free worker ("position": 0 = next)
        started    running ("started_at")
        retrying   an attempt failed and another is coming ("attempt", "max_attempts", "next_try_in", "error")
        failed     retries used up, or an error that won't fix itself ("error", "attempts", "permanent")."""
    if REVIEW_QUEUE == "inline":
        return None
    job = _current_job(thread_id)
    if job is None:
        return None
    status = _status(job)
    if status in ("finished", "canceled"):
        return None
    max_attempts = job.meta.get("max_attempts", 1)
    attempts = job.meta.get("attempts", 0)  # attempts started so far (_count_attempt, in the worker)
    # The attempt running now, or for a job waiting to (re)run, the one that comes next
    attempt = attempts if status == "started" else attempts + 1
    info = {"status": status, "position": None, "started_at": job.started_at, "error": None,
            "attempt": attempt, "max_attempts": max_attempts, "next_try_in": None, "permanent": False}
    if status == "failed" and (job.retries_left or 0) > 0 and not job.meta.get("permanent_error"):
        # The moment between an attempt failing and RQ scheduling the next one: it's about to retry
        status = "scheduled"
    if status in ("failed", "stopped"):
        error = _last_error(job) or "The review step failed."
        info |= {"status": "failed", "error": error, "attempts": max(attempts, 1),
                 "permanent": bool(job.meta.get("permanent_error"))}  # set by _on_failure
    elif status == "scheduled":  # failed, waiting for the next automatic attempt
        from rq.registry import ScheduledJobRegistry
        from rq.utils import now
        try:
            when = ScheduledJobRegistry(queue=get_queue()).get_scheduled_time(job)
            info["next_try_in"] = max(0, int((when - now()).total_seconds()))
        except Exception:  # noqa: BLE001  (not in the registry any more: about to run)
            info["next_try_in"] = 0
        info |= {"status": "retrying", "error": _last_error(job)}
    elif status == "queued" and attempt > 1:  # a retry back on the queue, waiting for a worker
        info |= {"status": "retrying", "error": _last_error(job), "next_try_in": 0,
                 "position": job.get_position()}
    elif status == "queued":
        info["position"] = job.get_position()
    return info


def retry(thread_id: str) -> None:
    """The Retry button: puts a failed step back on the queue, with the same automatic retries again.
    run_review_job then continues from the last saved step."""
    job = _current_job(thread_id)
    if job is not None and _status(job) in ("failed", "stopped"):
        job.retries_left = job.meta.get("max_attempts", 1) - 1
        job.meta.update(attempts=0, permanent_error=False, last_error=None)  # a fresh round: "attempt 1 of 3" again
        # Pressing Retry is a new request: the next attempts belong to it (automatic retries keep the old one)
        job.meta["request_id"] = current_request_id() or job.meta.get("request_id")
        job.save()
        job.requeue()


# ---------- worker side: run one step ----------

@lru_cache(maxsize=1)
def _graph():
    """Built once per worker process (RQ's SimpleWorker runs every job in the same process), so the
    database pool, the embedding model and Docling stay loaded between reviews."""
    from agent.graph import build_graph
    from storage.postgres_store import get_checkpointer, get_store
    return build_graph(get_checkpointer(), get_store())


def _count_attempt() -> None:
    """Counts each attempt in the job's metadata (shown as "attempt 2 of 3" in the app)."""
    from rq import get_current_job
    job = get_current_job()
    if job is not None:
        job.meta["attempts"] = job.meta.get("attempts", 0) + 1
        job.save_meta()


def _on_failure(exc: BaseException) -> None:
    """Called when an attempt fails, before the worker decides about retrying:
    - remembers the error in the job's metadata, so the app can show it while the job waits to retry
      (RQ keeps no result for an attempt that will be retried);
    - if the error won't fix itself, cancels the remaining automatic retries. The worker decides from the
      job object it is running, which is the one get_current_job() returns."""
    from rq import get_current_job
    job = get_current_job()
    if job is None:  # inline mode: no queue, nothing to record
        return
    name = type(exc).__name__ if type(exc).__module__ == "builtins" else f"{type(exc).__module__}.{type(exc).__name__}"
    job.meta["last_error"] = f"{name}: {str(exc).splitlines()[0] if str(exc) else ''}"[:300]
    if is_permanent(exc) and job.retries_left:
        job.meta["permanent_error"] = True
        job.retries_left = 0
    job.save_meta()


def run_review_job(thread_id: str, kind: str, payload) -> str:
    """Runs one review step until the next interrupt or the end. Called by the worker (or inline)."""
    from langgraph.types import Command

    from rq import get_current_job

    from components import metrics, request_context
    from components.tracing import run_config
    from storage import pg_records as records
    metrics.start_metrics_server()  # the worker's /metrics for Prometheus (only where METRICS_PORT is set)
    _count_attempt()
    started = time.perf_counter()
    # The request that queued this step (job meta), so the logs, the LLM calls and the guardrail events of this
    # attempt carry its id. Inline mode (no worker) already runs inside that request.
    job = get_current_job()
    request_id = (job.meta.get("request_id") if job else None) or request_context.current_request_id()
    request_context.set_request(request_id, thread_id)
    attempt_id = None
    try:  # the trail: one job_attempts row per attempt (a failed write must not stop the review)
        attempt_id = records.start_attempt(request_id=request_id, thread_id=thread_id, job_id=job.id if job else None,
                                           kind=kind, attempt=job.meta.get("attempts") if job else 1,
                                           worker=job.worker_name if job else "inline")
    except Exception as exc:  # noqa: BLE001
        log.warning("Couldn't record the attempt: %s", exc)
    try:
        graph = _graph()
        config = run_config(thread_id, source="app", request_id=request_id)
        snapshot = graph.get_state(config)
        waiting = any(task.interrupts for task in snapshot.tasks)
        if snapshot.next and not waiting:
            # A previous attempt stopped half way (a crash, a timeout, a retried job): the checkpointer saved
            # every finished step, so invoke(None) carries on from there instead of starting again.
            graph.invoke(None, config)
        elif kind == "start":
            graph.invoke(payload, config)
        else:
            graph.invoke(Command(resume=payload), config)
    except Exception as exc:
        outcome = "permanent_error" if is_permanent(exc) else "error"
        metrics.JOBS.labels(kind, outcome).inc()
        _on_failure(exc)
        _finish_attempt(attempt_id, outcome, f"{type(exc).__name__}: {str(exc).splitlines()[0][:300] if str(exc) else ''}")
        raise
    metrics.JOBS.labels(kind, "ok").inc()
    metrics.JOB_SECONDS.labels(kind).observe(time.perf_counter() - started)
    _finish_attempt(attempt_id, "ok")
    return thread_id


def _finish_attempt(attempt_id: int | None, outcome: str, error: str | None = None) -> None:
    if attempt_id is None:
        return
    try:
        from storage import pg_records as records
        records.finish_attempt(attempt_id, outcome, error)
    except Exception as exc:  # noqa: BLE001
        log.warning("Couldn't record the attempt's outcome: %s", exc)


def _flaky_test_job(counter_key: str, fail_times: int, permanent: bool = False) -> str:
    """Only for scripts/test_review_queue.py: fails the first `fail_times` attempts (counted in Redis,
    since every attempt may run in a different worker process), then succeeds. permanent=True raises a
    FileNotFoundError instead, which must not be retried."""
    _count_attempt()
    try:
        attempt = redis_connection().incr(counter_key)
        redis_connection().expire(counter_key, 3600)
        if permanent:
            raise FileNotFoundError("uploads/test-missing.pdf")
        if attempt <= fail_times:
            raise ConnectionError(f"simulated temporary error (attempt {attempt})")
        return f"succeeded on attempt {attempt}"
    except Exception as exc:
        _on_failure(exc)
        raise
