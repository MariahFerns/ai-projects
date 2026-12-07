"""Runtime metrics for Prometheus: how the system behaves right now (Grafana dashboard "Runtime").

Two kinds of monitoring, two tools:
    Grafana over Postgres (grafana/dashboards/*): BUSINESS facts from stored records: verdicts, 👎 causes,
        evaluation runs. They answer "how good are the reviews?".
    Prometheus (this module): RUNTIME behaviour, sampled every 15 s: API requests and latency, queue depth,
        job durations and failures, LLM call latency and tokens, guardrail decisions. They answer "is it healthy
        and fast right now?", and keep working when the database is the problem.

Each process exposes its own numbers on /metrics: the API at http://localhost:8000/metrics, a worker on
METRICS_PORT (start_metrics_server). Prometheus (prometheus/prometheus.yml) collects them; nothing is pushed.

LlmMetrics is a LangChain callback: added to every run config (components/tracing.run_config), it times every
LLM call made inside the graph or the chat and counts its tokens, without changing any node.
LlmCallLog, below it, is the durable twin: the same calls written to Postgres, one row each, per review.
"""

import logging
import os
import threading
import time

from langchain_core.callbacks import BaseCallbackHandler
from prometheus_client import Counter, Gauge, Histogram, start_http_server

API_REQUESTS = Counter("api_requests_total", "API requests", ["method", "route", "status"])
API_LATENCY = Histogram("api_request_seconds", "API request duration", ["method", "route"],
                        buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10))
QUEUE_DEPTH = Gauge("review_queue_depth", "Review steps waiting in the Redis queue")
JOBS = Counter("review_jobs_total", "Review steps run by workers", ["kind", "outcome"])
JOB_SECONDS = Histogram("review_job_seconds", "Duration of one review step", ["kind"],
                        buckets=(5, 15, 30, 60, 120, 300, 600, 1200))
LLM_CALLS = Counter("llm_calls_total", "LLM calls", ["model", "outcome"])
LLM_SECONDS = Histogram("llm_call_seconds", "LLM call duration", ["model"], buckets=(0.5, 1, 2, 5, 10, 20, 40, 80))
LLM_TOKENS = Counter("llm_tokens_total", "LLM tokens", ["model", "kind"])
GUARDRAIL_EVENTS = Counter("guardrail_events_total", "Guardrail decisions", ["kind", "action"])
ASSISTANT_ROUTES = Counter("assistant_routes_total", "Supervisor routing decisions", ["intent", "router"])


class LlmMetrics(BaseCallbackHandler):
    """Times every LLM call and counts its tokens (Groq reports them in llm_output["token_usage"])."""

    def __init__(self):
        self._started: dict = {}

    def _model(self, serialized: dict | None, kwargs: dict) -> str:
        # LangChain's standard place for the model is the call metadata (ls_model_name). What happened without
        # it: langchain_groq no longer puts the model in invocation_params, so every call was recorded as
        # "ChatGroq" (the class name), GPT-OSS and Qwen looked the same, and no price matched in llm_prices.
        meta = kwargs.get("metadata") or {}
        params = kwargs.get("invocation_params") or {}
        return str(meta.get("ls_model_name") or params.get("model") or params.get("model_name")
                   or (serialized or {}).get("name") or "unknown")

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._started[run_id] = (time.perf_counter(), self._model(serialized, kwargs))

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        self._started[run_id] = (time.perf_counter(), self._model(serialized, kwargs))

    def on_llm_end(self, response, *, run_id, **kwargs):
        started, model = self._started.pop(run_id, (None, "unknown"))
        if started is not None:
            LLM_SECONDS.labels(model).observe(time.perf_counter() - started)
        LLM_CALLS.labels(model, "ok").inc()
        usage = (response.llm_output or {}).get("token_usage") or {}
        for kind in ("prompt_tokens", "completion_tokens"):
            if usage.get(kind):
                LLM_TOKENS.labels(model, kind.split("_")[0]).inc(usage[kind])

    def on_llm_error(self, error, *, run_id, **kwargs):
        _, model = self._started.pop(run_id, (None, "unknown"))
        LLM_CALLS.labels(model, "error").inc()


class LlmCallLog(BaseCallbackHandler):
    """Writes one row per LLM call to the llm_calls table: model, input and output tokens, latency, and which
    review, request and graph node it was for. This is the per-review token history.

    Why a table next to the Prometheus counters above: those are in memory, summed per model, and gone on a
    restart. A run that crashed lost its token count this way. Rows keep every call, per review, for good.

    One instance per run (tracing.run_config creates it with the run's thread_id, request_id and source).
    The node comes from LangGraph's callback metadata (langgraph_node), e.g. run_precheck or classify_document.
    A failed write is logged, never raised: the record must not break the review it records."""

    def __init__(self, *, thread_id: str | None, request_id: str | None, source: str | None):
        self.thread_id, self.request_id, self.source = thread_id, request_id, source
        self._started: dict = {}

    def _start(self, serialized, run_id, kwargs) -> None:
        node = (kwargs.get("metadata") or {}).get("langgraph_node")
        self._started[run_id] = (time.perf_counter(), LlmMetrics._model(self, serialized, kwargs), node)

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self._start(serialized, run_id, kwargs)

    def on_llm_start(self, serialized, prompts, *, run_id, **kwargs):
        self._start(serialized, run_id, kwargs)

    def _write(self, run_id, outcome: str, usage: dict, error: str | None = None) -> None:
        started, model, node = self._started.pop(run_id, (None, "unknown", None))
        try:
            from components.request_context import current_request_id
            from storage import pg_records as records

            records.record_llm_call(
                request_id=self.request_id or current_request_id(), thread_id=self.thread_id, source=self.source,
                node=node, model=model, input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                latency_ms=int((time.perf_counter() - started) * 1000) if started else None,
                outcome=outcome, error=error)
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("Couldn't record an LLM call: %s", exc)

    def on_llm_end(self, response, *, run_id, **kwargs):
        self._write(run_id, "ok", (response.llm_output or {}).get("token_usage") or {})

    def on_llm_error(self, error, *, run_id, **kwargs):
        self._write(run_id, "error", {}, f"{type(error).__name__}: {str(error).splitlines()[0][:300] if str(error) else ''}")


_server_lock = threading.Lock()
_server_started = False


def start_metrics_server() -> None:
    """For processes without a web server (the RQ worker): serve /metrics on METRICS_PORT, once.
    Does nothing when METRICS_PORT isn't set (e.g. the Streamlit app, scripts)."""
    global _server_started
    port = os.getenv("METRICS_PORT")
    with _server_lock:
        if port and not _server_started:
            start_http_server(int(port))
            _server_started = True
