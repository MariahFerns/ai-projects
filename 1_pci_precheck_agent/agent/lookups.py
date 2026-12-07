"""Read-only lookups shared by the review chat (agent/chat.py) and the MCP server (mcp_server/server.py).

Each function returns plain text ready for an LLM to read: passages with where they come from, or a
review's results. Keeping them here means the chat's LangChain tools and the MCP tools are thin wrappers
over the same code, so both always give the same answers (and a fix in one place fixes both).
Nothing here writes data or calls an LLM.
"""

import re

from components import guardrails, vector_store
from storage import pg_records as records


def _passages(chunks: list[dict], label) -> str:
    """Numbered passages, each headed by where it comes from: "[1] policy.pdf, page 2\\n<text>".
    Card numbers are removed (output rail): stored evidence never has them, but this is the last gate before
    text leaves through the chat tools or the MCP server."""
    text = "\n\n".join(f"[{n}] {label(c)}\n{c['text']}" for n, c in enumerate(chunks, start=1)) or "Nothing found."
    return guardrails.redact_card_numbers(text)


def evidence_passages(thread_id: str, query: str, k: int) -> str:
    """The k passages of one review's uploaded files that best match the query."""
    return _passages(vector_store.search_evidence(thread_id, query, k), lambda c: c["location"])


def evidence_text_matches(thread_id: str, text: str, limit: int) -> str:
    """The passages of one review's uploaded files that literally contain `text` (every word of it, any case),
    no embeddings involved. Each is marked "exact phrase" when the words also appear together, in order."""
    words = list(dict.fromkeys(re.findall(r"\w+", text.lower())))  # unique, in order
    if not words:
        return "Give some words to look for."
    phrase = " ".join(re.findall(r"\w+", text.lower()))
    chunks = vector_store.find_evidence_text(thread_id, words, limit)
    if not chunks:
        return f"Not found: no passage of this review contains all of: {', '.join(words)}."

    def label(c: dict) -> str:
        found = phrase in " ".join(re.findall(r"\w+", c["text"].lower()))
        return f"{c['location']} ({'exact phrase' if found else 'all words, not as one phrase'})"
    return _passages(chunks, label)


def standard_passages(query: str, requirement: str | None, k: int) -> str:
    """PCI DSS standard passages. requirement ("12.10" or "12.1.2") limits the search to that section."""
    # Models sometimes ask for just a requirement number, so either argument is enough
    query = query or f"PCI DSS requirement {requirement}"
    section = ".".join(requirement.split(".")[:2]) if requirement else None  # 12.1.2 -> 12.1 (the filter's level)
    chunks = vector_store.search_standard(query, section, k)
    return _passages(chunks, lambda c: f"PCI DSS {', '.join(c['requirements'][:4]) or 'general text'}, page {c['page']}")


def playbook_text(query: str, k: int, precheck_id: str | None = None, section: str | None = "prechecks") -> str:
    """Remediation playbook entries: "prechecks" (how a client fixes a gap) or "failure_patterns"."""
    entries = vector_store.search_playbook(query, k, section=section, precheck_id=precheck_id)
    return "\n\n".join(e["text"] for e in entries) or "Nothing found."


def review_results_text(thread_id: str, precheck_id: str | None = None, include_assessor_rating: bool = False) -> str:
    """A review's results: every check's agent and final verdict and reason, plus the client report.
    With precheck_id: that one check in detail (evidence quote, location and, if asked, the assessor's rating).

    include_assessor_rating: the assessor's 👍/👎 and reason are internal feedback. The review chat (used by
    the assessors themselves) passes True; the MCP server, whose clients are outside AI tools, leaves it off,
    so ratings reach MCP clients only through the scope-gated get_assessor_feedback tool."""
    run = records.get_run(thread_id)
    if not run:
        return f"No review with id {thread_id}."
    if not run.get("results"):
        return "This review has no precheck results yet."
    final = (run.get("summary") or {}).get("final_verdicts", {})
    ratings = {r["precheck_id"]: r for r in run.get("review") or []}
    results = run["results"]
    if precheck_id:
        results = [r for r in results if r["precheck_id"].lower() == precheck_id.lower()]
        if not results:
            return f"No precheck {precheck_id} in this review. Checks: {', '.join(r['precheck_id'] for r in run['results'])}"
    lines = [f"File(s): {run['file_name']} | type: {run.get('doc_type')} | status: {run.get('status')}"]
    for r in results:
        rating = ratings.get(r["precheck_id"], {})
        line = (f"- {r['precheck_id']} ({r['title']}, PCI DSS {r['requirement']}): agent verdict {r['verdict']}, "
                f"final verdict {final.get(r['precheck_id'], r['verdict'])}. Reason: {r['reason']}")
        if precheck_id:  # one check: add the details
            if r.get("evidence_quote"):
                line += f' Evidence: "{r["evidence_quote"]}" ({r["location"]}).'
            if rating and include_assessor_rating:
                line += f" Assessor: {'👍' if rating['rating'] == 'up' else '👎'} {rating.get('reason') or ''}"
        lines.append(line)
    report = run.get("report") or {}
    if report.get("markdown") and not precheck_id:
        lines.append(f"\nClient report:\n{report['markdown']}")
    return "\n".join(lines)


def assessor_feedback_text(thread_id: str) -> str:
    """SENSITIVE: the assessor's 👍/👎 for each check of a review, their reasons, and the thumbs-down analysis
    outcome. Internal quality control, not for AI clients: the MCP server serves it only to staff tokens."""
    if not records.get_run(thread_id):
        return f"No review with id {thread_id}."
    rows = records.feedback_for(thread_id)
    if not rows:
        return "No assessor feedback for this review."
    lines = []
    for f in rows:
        line = f"- {f['precheck_id']}: {'👍' if f['rating'] == 'up' else '👎'} agent said {f['llm_verdict']}"
        if f["rating"] == "down":
            line += f", assessor says {f['correct_verdict']} (cause: {f['cause']}). Reason: {f['assessor_reason'] or '-'}"
            if f["justified"]:
                line += (f" | Analysis: justified={f['justified']}, root cause {f['root_cause']}, "
                         f"fix {f['fix_type']} ({f['analysis_status']})")
        if f["source"] == "demo":
            line += " [demo data]"
        lines.append(line)
    return "\n".join(lines)
