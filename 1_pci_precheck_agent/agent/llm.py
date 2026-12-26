"""LLM call helpers shared by the review graph, the client report, the chat and the thumbs-down analysis.

Kept in their own module (not in nodes.py) so code that runs without Docling, like the thumbs-down
analysis in its slim scheduler container, can use them: importing nodes.py would load Docling.

Output validation, compared with a validator library such as Guardrails AI: ask_structured makes the LLM
fill a Pydantic model (with_structured_output), so the FORMAT is guaranteed (types, allowed verdict values).
The FACTS are then checked in code against the source, where a generic validator can't look: the quoted
evidence must really be in the document (verify_evidence in nodes.py), every failed check must appear in the
client report (report.py), every number in an analytics insight must come from the data (analytics.py).
"""

import re
import threading
import time

import groq

from config import get_llm, llm

# The same two errors from either route (config.LLM_PROVIDER): Groq's client, or the OpenAI client that talks to
# OpenRouter. OpenRouter passes Groq's own error text through ("try again in 3.42s", "tool_use_failed"), so the
# handling below reads both the same way. Images without the OpenAI client (the Groq-only route) skip it.
try:
    import openai

    RATE_LIMIT_ERRORS = (groq.RateLimitError, openai.RateLimitError)
    BAD_REQUEST_ERRORS = (groq.BadRequestError, openai.BadRequestError)
except ImportError:
    RATE_LIMIT_ERRORS, BAD_REQUEST_ERRORS = (groq.RateLimitError,), (groq.BadRequestError,)


def retryable_model_error(exc: Exception) -> bool:
    """For agents' ModelRetryMiddleware (the chat, the thumbs-down analysis): a rate limit, or "tool_use_failed"
    (the model wrote a malformed tool call; asking again usually works). Anything else is a real error."""
    return isinstance(exc, RATE_LIMIT_ERRORS) or (isinstance(exc, BAD_REQUEST_ERRORS) and "tool_use_failed" in str(exc))


# How often calls had to be retried, and how long this process waited on rate limits. scripts/run_samples.py
# reports them, so two models can be compared fairly: a model on a higher rate limit waits less, and wall-clock
# time minus these waits is the time the model itself took.
RETRY_STATS = {"rate_limit": 0, "tool_use_failed": 0, "output_parse_failed": 0, "rate_limit_wait_s": 0.0}
_stats_lock = threading.Lock()  # prechecks run in parallel threads


def _count(kind: str, wait: float = 0.0) -> None:
    with _stats_lock:
        RETRY_STATS[kind] += 1
        RETRY_STATS["rate_limit_wait_s"] += wait


def _with_retry(call, attempts: int = 6, max_wait: float = 120):
    """Retries an LLM call on Groq's rate limit (waiting as long as Groq asks) and on a missed tool call.
    max_wait: give up instead of waiting longer than this many seconds. The per-minute limit asks for seconds,
    so those are waited out; a used-up DAILY limit asks for minutes ("try again in 5m34s"), and waiting that out
    six times would stall a review for half an hour, so the call fails and the check comes out "could not be
    run". Optional steps (the vision step) pass a smaller max_wait."""
    for attempt in range(attempts):
        try:
            return call()
        except RATE_LIMIT_ERRORS as exc:
            # Groq's message says e.g. "Please try again in 3.42s" or "in 5m34.3s": wait exactly that long
            # (+1 s margin). If the message has no time, wait 5 s, 10 s, 15 s, ... (longer after each failure)
            wait = re.search(r"try again in (?:(\d+)m)?([\d.]+)s", str(exc))
            seconds = (int(wait.group(1) or 0) * 60 + float(wait.group(2)) + 1) if wait else 5 * (attempt + 1)
            if seconds > max_wait:
                raise
            _count("rate_limit", seconds)
            time.sleep(seconds)
        except BAD_REQUEST_ERRORS as exc:
            # "tool_use_failed": the model sometimes writes malformed structured output; asking again
            # usually works. "output_parse_failed" is the same slip in another form: GPT-OSS 20B once wrote its
            # reasoning as the answer instead of the tool call (scripts/compare_table_mapping.py, 2026-12-09).
            # Any other bad request is a real error, so raise it.
            kind = next((k for k in ("tool_use_failed", "output_parse_failed") if k in str(exc)), None)
            if kind is None or attempt == attempts - 1:
                raise
            _count(kind)
    return call()  # last try: if this fails too, the error goes to the caller


def _call_config() -> dict | None:
    """Inside a graph run (or the chat, the assistant): None, the run's own callbacks already record the call.
    Outside any run (a script calling these helpers directly): callbacks of our own, so the call is still
    counted and written to llm_calls. LangChain keeps the active run's config in a context variable."""
    from langchain_core.runnables.config import var_child_runnable_config

    if var_child_runnable_config.get() is not None:
        return None
    from components.tracing import standalone_callbacks
    return {"callbacks": standalone_callbacks()}


def ask_structured(schema, prompt: str, attempts: int = 6, model: str | None = None, provider: str | None = None):
    """LLM call with structured output.

    with_structured_output(PydanticModel) makes the LLM fill in that model's fields (through tool
    calling) and returns an instance of the model, e.g. a PrecheckAnswer with .verdict and .reason,
    instead of free text that would have to be parsed.

    At temperature 0 the same prompt gives the same answer, so a retry after "tool_use_failed" (the model
    wrote prose instead of calling the tool) would just fail again. Retries therefore add a plain
    instruction to answer through the tool. The first attempt is the prompt unchanged.

    model: another Groq model for this call (e.g. TABLE_MAP_MODEL, CLASSIFY_MODEL); None = LLM_MODEL.
    provider: another route than LLM_PROVIDER for this call (the report judge: "groq")."""
    nudge = (f"\n\nAnswer only by calling the {schema.__name__} tool with every field filled in. "
             "No prose and no markdown outside the tool call.")
    tries, config = [0], _call_config()
    client = llm if model is None and provider is None else get_llm(model, provider)

    def call():
        tries[0] += 1
        return client.with_structured_output(schema).invoke(prompt if tries[0] == 1 else prompt + nudge, config)
    return _with_retry(call, attempts)


def ask_text(prompt: str, attempts: int = 6) -> str:
    """LLM call returning plain text (markdown)."""
    config = _call_config()
    return _with_retry(lambda: llm.invoke(prompt, config).content, attempts).strip()
