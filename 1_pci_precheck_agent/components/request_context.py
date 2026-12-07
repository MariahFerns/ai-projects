"""One request id that follows a request through every hop, so it can be tracked end to end.

The problem it solves: a review is several hops in different processes. The API (or the app) accepts it, Redis
queues it, a worker runs it, possibly more than once when a step is retried, and inside the worker the graph
makes dozens of LLM calls and guardrail decisions. Each hop had its own id (a job id, a thread id, a Langfuse
trace id) or none, so "what happened to the upload Bob made at 10:42?" meant matching timestamps by hand.

How: a request id is minted where a request enters (the API middleware, the app's backend, a script) and carried
along. In the API, the caller can send it as the X-Request-ID header, and it always comes back in the response
header, so a client's report can be matched to ours. It travels in the RQ job's meta, so a worker attempt (and
its retries) run under it, and run_config puts it on the Langfuse trace and on every LLM call row.

Inside one process it lives in a context variable: set once at the entry, read anywhere below without passing
it through every function. Context variables are per thread and per asyncio task, so parallel requests in the
API don't see each other's id. (LangGraph runs parallel branches in threads it starts itself. Those don't
inherit the variable, which is why run_config binds the id to the LLM-call logger explicitly.)

Where it ends up: the tables requests, job_attempts, llm_calls and guardrail_events (docker/init.sql), every
log line of the API and the worker (RequestIdFilter), and the Langfuse trace metadata. scripts/trace_review.py,
the 🧾 Trail in the app and GET /reviews/{id}/trail read it back.

Compared with a tracing standard (OpenTelemetry's trace id and spans): the same idea, much smaller. One id per
request, no span tree. Langfuse already holds the detailed span tree for the LLM part, so this adds only the
glue between the hops that Langfuse doesn't see (the API, the queue, the worker's attempts).
"""

import contextvars
import logging
import time
import uuid
from contextlib import contextmanager

log = logging.getLogger(__name__)

_request_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)
_thread_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("thread_id", default=None)
HEADER = "X-Request-ID"


def new_request_id() -> str:
    return f"req-{uuid.uuid4().hex[:16]}"


def current_request_id() -> str | None:
    return _request_id.get()


def set_request(request_id: str | None, thread_id: str | None = None) -> None:
    """Sets both, so a new request never shows the previous one's review in its log lines."""
    _request_id.set(request_id)
    _thread_id.set(thread_id)


@contextmanager
def request(kind: str, source: str, *, request_id: str | None = None, thread_id: str | None = None,
            user_name: str | None = None, role: str | None = None, route: str | None = None):
    """Runs a block as one recorded request: sets the id, writes the `requests` row, and on the way out its
    duration and error. Yields a dict where the block can fill in what it learns (e.g. {"thread_id": new_id}).
    For callers that aren't the API middleware: the app's local backend and scripts."""
    request_id = request_id or new_request_id()
    tokens = (_request_id.set(request_id), _thread_id.set(thread_id))
    record(request_id, kind=kind, source=source, thread_id=thread_id, user_name=user_name, role=role, route=route)
    started, outcome = time.perf_counter(), {"request_id": request_id, "thread_id": None, "error": None}
    try:
        yield outcome  # the same dict is read below, so what the block puts in it is recorded
    except Exception as exc:
        outcome["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
        raise
    finally:
        finish(request_id, duration_ms=int((time.perf_counter() - started) * 1000), error=outcome["error"],
               thread_id=outcome.get("thread_id"))
        _request_id.reset(tokens[0])
        _thread_id.reset(tokens[1])


def attach_thread(thread_id: str) -> None:
    """The current request turned out to concern this review (a new review gets its id only half way through
    POST /reviews): remember it here and on the request's row."""
    _thread_id.set(thread_id)
    if request_id := _request_id.get():
        finish(request_id, thread_id=thread_id)


# Writes go through these: the trail is for debugging, so a failed write is logged, never raised
def record(request_id: str, **fields) -> None:
    try:
        from storage import pg_records as records
        records.record_request(request_id, **fields)
    except Exception as exc:  # noqa: BLE001
        log.warning("Couldn't record request %s: %s", request_id, exc)


def finish(request_id: str, **fields) -> None:
    try:
        from storage import pg_records as records
        records.finish_request(request_id, **fields)
    except Exception as exc:  # noqa: BLE001
        log.warning("Couldn't finish request %s: %s", request_id, exc)


class RequestIdFilter(logging.Filter):
    """Adds request_id and thread_id to every log record, so `docker logs ... | findstr req-...` shows one
    request's lines across the API and the worker."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = _request_id.get() or "-"
        record.thread_id = _thread_id.get() or "-"
        return True


def configure_logging(level: int = logging.INFO) -> None:
    """One log format for the API and the worker, with the request id on every line. Safe to call twice."""
    root = logging.getLogger()
    if any(isinstance(f, RequestIdFilter) for h in root.handlers for f in h.filters):
        return
    handler = logging.StreamHandler()
    handler.addFilter(RequestIdFilter())
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s [%(request_id)s %(thread_id)s] %(name)s: %(message)s"))
    root.addHandler(handler)
    root.setLevel(level)
    # HTTP clients log every call at INFO (Groq, Langfuse, the test client): noise next to our own lines
    for noisy in ("httpx", "httpx2", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
