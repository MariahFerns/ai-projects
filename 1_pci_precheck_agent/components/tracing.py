"""Langfuse tracing: see every step of a review (nodes, LLM calls, retrievals) in the Langfuse UI.

How it works: Langfuse's LangChain CallbackHandler is put in the run config. LangGraph passes the config
to every node, and every LangChain call made inside a node (the LLM through ask_structured / ask_text,
the PGVector retrievers, the parallel Send tasks) inherits it. So the whole run is recorded as one trace
with nested spans, without changing any node: prompts, outputs, token usage, latency and retrieved chunks.

One review = one Langfuse SESSION. A review runs as several graph.invoke calls (the start, then a resume
after each pause: confirm type, assessor review, report request), and each call is one trace. They all
carry session id = the review's thread_id, and so do the chat's traces, so Langfuse groups them together.

Scores (e.g. the assessor's 👍/👎, report quality) are attached to the session with score().

Compared with Arize Phoenix and LangSmith (the other common LLM tracers), and why Langfuse alone:
    - One tool covers what those two do between them: LangChain/LangGraph traces with nested spans, sessions,
      scores and evaluations (LangSmith's strength), and self-hosting with open source (Phoenix's strength).
    - Self-hostable matters here: traces contain client evidence text, and a regulated client may require that
      it never leaves our servers. LangSmith is hosted-first; Langfuse runs in our own Docker if needed.
    - Running two or three tracers on the same calls would double the overhead and split the evidence of one
      run across tools, for no extra insight.
If the Langfuse keys are missing, or LANGFUSE_TRACING_ENABLED=false, everything here does nothing.
Traces contain prompts built from document text, so they pass through guardrails.mask_for_trace first:
card numbers removed, names, emails and phone numbers replaced. For real client evidence, also self-host
(inside the network, retention set, telemetry off) or send traces through OpenTelemetry to the stack the firm
already runs: README, "Self-hosting Langfuse for real client evidence", has why an MIT licence alone doesn't settle it.
"""

import logging
from functools import lru_cache

from config import (EMBED_BACKEND, LANGFUSE_BASE_URL, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY,
                    MAX_PARALLEL_CHECKS, RETRIEVAL_SEARCH_TYPE, TRACING_ENABLED)

log = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _llm_metrics():
    from components.metrics import LlmMetrics

    return LlmMetrics()


@lru_cache(maxsize=1)  # one client per process: it batches events and sends them in the background
def get_langfuse():
    """The Langfuse client, or None when tracing is off."""
    if not TRACING_ENABLED:
        return None
    from langfuse import Langfuse

    from components.guardrails import mask_for_trace

    # mask: every input/output sent to Langfuse passes through it first, so traces never hold card numbers,
    # names, emails or phone numbers from client evidence (the LLM still sees names; the trace doesn't)
    return Langfuse(public_key=LANGFUSE_PUBLIC_KEY, secret_key=LANGFUSE_SECRET_KEY, base_url=LANGFUSE_BASE_URL,
                    mask=mask_for_trace)


def run_config(thread_id: str, *, source: str, session_id: str | None = None, extra: dict | None = None,
               run_name: str = "pci_precheck_review", request_id: str | None = None) -> dict:
    """The config for graph.invoke / get_state: which thread, how parallel, and (if on) Langfuse tracing.

    thread_id   the LangGraph thread (a review, or a review's chat)
    source      who is running it: "app", "run_samples", "test", "chat" (shown as the Langfuse user)
    session_id  the Langfuse session; defaults to thread_id (the chat passes its review's thread_id). It is also
                the review id the LLM calls are recorded under, so a review's chat counts towards the review
    request_id  the request this run belongs to (components/request_context.py); defaults to the current one
    extra       more configurable values, e.g. {"remember": False}
    """
    from components.metrics import LlmCallLog
    from components.request_context import current_request_id

    request_id = request_id or current_request_id()
    config = {
        "configurable": {"thread_id": thread_id, **(extra or {})},
        "max_concurrency": MAX_PARALLEL_CHECKS,
        "run_name": run_name,  # the trace's name in Langfuse
        "callbacks": [
            _llm_metrics(),  # Prometheus: times every LLM call and counts its tokens (in memory, per model)
            # Postgres: one llm_calls row per call, per review and request (the durable token history). Bound
            # here, not read from the context variable later: LangGraph runs parallel branches in its own threads
            LlmCallLog(thread_id=session_id or thread_id, request_id=request_id, source=source),
        ],
        # request_id in the metadata: shown on the Langfuse trace, so a trace can be found from a request id
        # (left out when there is none: Langfuse warns "Propagated attribute 'metadata.request_id' is None" per call)
        "metadata": {"request_id": request_id} if request_id else {},
    }
    if get_langfuse() is not None:
        from langfuse.langchain import CallbackHandler

        config["callbacks"].append(CallbackHandler())  # uses the client created by get_langfuse()
        # Special metadata keys the Langfuse handler turns into trace attributes
        config["metadata"] |= {
            "langfuse_session_id": session_id or thread_id,
            "langfuse_user_id": source,
            "langfuse_tags": [source, EMBED_BACKEND, RETRIEVAL_SEARCH_TYPE] + ([request_id] if request_id else []),
        }
    return config


def standalone_callbacks(source: str = "script") -> list:
    """Callbacks for an LLM call made OUTSIDE a run_config run (a script calling ask_structured directly, or
    compare_image_reading's vision calls): without them such calls weren't counted anywhere. Inside a run the
    run's own callbacks are inherited, and these aren't used (agent/llm.py checks which case it is)."""
    from components.metrics import LlmCallLog
    from components.request_context import current_request_id

    return [_llm_metrics(), LlmCallLog(thread_id=None, request_id=current_request_id(), source=source)]


def score(session_id: str, name: str, value, comment: str | None = None, data_type: str | None = None) -> None:
    """Attaches a score to a review's session (e.g. assessor_rating = 1 for 👍). Tracing problems must never
    break a review, so errors are logged, not raised."""
    client = get_langfuse()
    if client is None:
        return
    try:
        kwargs = {"data_type": data_type} if data_type else {}
        client.create_score(name=name, value=value, session_id=session_id, comment=comment, **kwargs)
    except Exception as exc:  # noqa: BLE001
        log.warning("Langfuse score %s not sent: %s", name, exc)


@lru_cache(maxsize=1)
def _project_id() -> str | None:
    """The Langfuse project these keys belong to (needed to build links into the UI)."""
    try:
        return get_langfuse().api.projects.get().data[0].id
    except Exception:  # noqa: BLE001 - links are a nice-to-have
        return None


def session_url(session_id: str) -> str | None:
    """A link to a session in the Langfuse UI (e.g. for the HTML reports), or None when tracing is off."""
    if get_langfuse() is None or not _project_id():
        return None
    return f"{(LANGFUSE_BASE_URL or 'https://cloud.langfuse.com').rstrip('/')}/project/{_project_id()}/sessions/{session_id}"


def flush() -> None:
    """Sends queued events now. Scripts call this before exiting (a long-running app sends in the background)."""
    client = get_langfuse()
    if client is not None:
        client.flush()
