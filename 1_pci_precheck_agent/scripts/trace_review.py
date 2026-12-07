r"""Prints everything that happened to a review (or to one request), oldest first, for debugging.

    .venv\Scripts\python scripts\trace_review.py <review id>       the whole review: every request, attempt, LLM call
    .venv\Scripts\python scripts\trace_review.py <request id>      one request only (req-…: from a response's
                                                                   X-Request-ID header, a log line, or the 🧾 Trail)

The same data as the app's 🧾 Trail and GET /reviews/{id}/trail (agent/review_service.review_trail): the tables
requests, job_attempts, llm_calls and guardrail_events, tied together by the request id. Then tokens per model
and the Langfuse link for the prompts and outputs.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.review_service import review_trail  # noqa: E402
from storage import pg_records as records  # noqa: E402


def describe(e: dict) -> str:
    if e["what"] == "request":
        return (f"REQUEST  {e['kind']} by {e.get('user_name') or '-'} ({e.get('role') or '-'}) via {e['source']}"
                f"{' ' + e['route'] if e.get('route') else ''} -> {e.get('http_status') or 'done'}"
                f" in {e.get('duration_ms') or '-'} ms{'  ERROR ' + e['error'] if e.get('error') else ''}")
    if e["what"] == "attempt":
        return (f"ATTEMPT  {e['kind']} step #{e.get('attempt') or 1} on {e.get('worker') or '-'} (job {e.get('job_id') or '-'})"
                f" -> {e['outcome']}{'  ' + e['error'] if e.get('error') else ''}")
    if e["what"] == "llm_call":
        return (f"LLM      {e.get('node') or e.get('source') or '-':22} {e['model']:22} {e['input_tokens']:>6} in "
                f"{e['output_tokens']:>5} out  {e.get('latency_ms') or '-':>6} ms"
                f"{'  ERROR ' + e['error'] if e.get('error') else ''}")
    return f"GUARD    {e['kind']} / {e['action']}"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    ident = sys.argv[1]
    request_id = ident if ident.startswith("req-") else None
    thread_id = ident
    if request_id:  # a request id: find its review first
        row = records._execute("SELECT thread_id FROM requests WHERE request_id = %s UNION "
                               "SELECT thread_id FROM llm_calls WHERE request_id = %s LIMIT 1", (request_id, request_id))
        if not row or not row[0]["thread_id"]:
            sys.exit(f"No review found for request {request_id}")
        thread_id = row[0]["thread_id"]
    trail = review_trail(thread_id)
    events = [e for e in trail["events"] if not request_id or e.get("request_id") == request_id]
    if not events:
        sys.exit(f"Nothing recorded for {ident}")
    print(f"Review {thread_id}" + (f", request {request_id}" if request_id else "") + f": {len(events)} events\n")
    last_request = None
    for e in events:
        if e.get("request_id") != last_request:  # a header line when the request changes
            last_request = e.get("request_id")
            print(f"--- {last_request or '(no request id)'}")
        print(f"{str(e['at'])[11:23]}  {describe(e)}")
    print("\nTokens per model (the whole review):")
    for u in trail["usage"]:
        cost = (f"${u['cost_usd']}  (${u['usd_per_million']} per million tokens)" if u["cost_usd"] is not None
                else "no price")
        print(f"  {u['model']:24} {u['calls']:>4} calls  {u['input_tokens']:>8} in  {u['output_tokens']:>7} out  {cost}")
    if trail.get("langfuse"):
        print(f"\nPrompts and outputs: {trail['langfuse']}")


if __name__ == "__main__":
    main()
