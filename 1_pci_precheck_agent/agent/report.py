"""Client remediation report: generate -> evaluate -> revise (a quality feedback loop).

After the summary the graph pauses (request_report) and asks how the report should be written,
e.g. "as a table" or "short email to the client". Then:

generate_report   the LLM writes the report from the final verdicts only
evaluate_report   two checks, combined into one list of problems:
                  - code: every failed/insufficient precheck is mentioned, no unknown precheck ids,
                    a markdown table exists if the instructions asked for one
                  - LLM judge: instructions followed, all issues covered, no claims the facts don't support
revise_report     rewrites the draft to fix the problems, then back to evaluate_report
finalize_report   after a clean evaluation, or MAX_REPORT_REVISIONS revisions (remaining problems are shown)

This is the "reflect" pattern (generate -> critique -> revise), made more reliable than a plain self-critique
prompt: the critic is half CODE (coverage of every failed check, no invented precheck ids, the format asked
for) and half an LLM judge, so the loop can't talk itself into "looks good"; and it's bounded
(MAX_REPORT_REVISIONS), so it can't loop forever or burn tokens.
"""

import re

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from agent.llm import ask_structured, ask_text
from agent.state import PrecheckState
from config import MAX_REPORT_REVISIONS, REPORT_JUDGE_MODEL, REPORT_JUDGE_PROVIDER
from components import guardrails, tracing, vector_store
from storage import pg_records as records

# Regular expressions used by the code checks in _code_checks:
# a precheck id: GEN-DATE / GEN-APPROVAL / ... or 2-4 capitals, a hyphen and 2 digits (ISP-01, PT-04)
PRECHECK_ID = re.compile(r"\b(?:GEN-[A-Z]+|[A-Z]{2,4}-\d{2})\b")
# a markdown table needs rows like "| a | b |" ...
TABLE_ROW = re.compile(r"^\s*\|.+\|\s*$", re.MULTILINE)
# ... and a separator line under the header like "|---|---|"
TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", re.MULTILINE)


# ---------- ask how to write it ----------

def request_report(state: PrecheckState) -> dict:
    # Pauses the graph. Resume with {"instructions": "..."} to write the report, or {"skip": True}.
    # (Same interrupt pattern as confirm_doc_type and assessor_review in nodes.py.)
    answer = interrupt({"type": "report_request", "summary": state["summary"],
                        "organisation": state["classification"].get("organisation")})
    if not isinstance(answer, dict) or answer.get("skip"):
        return {"report_instructions": None}  # None = "no report" (route_after_request ends the run)
    # "" (empty instructions) is different from None: write a report in the default format
    return {"report_instructions": (answer.get("instructions") or "").strip()}


def route_after_request(state: PrecheckState) -> str:
    return "__end__" if state.get("report_instructions") is None else "generate_report"


# ---------- facts the report may use ----------
# The LLM writer and the LLM judge both get the SAME facts text, built only from the final verdicts.
# Giving the LLM nothing else leaves it less to invent.

def _issues(state: PrecheckState) -> list[str]:
    """Ids of the checks that did not pass: the report must mention every one of them."""
    final = state["summary"]["final_verdicts"]
    return [pid for pid, verdict in final.items() if verdict != "pass"]


def _facts(state: PrecheckState) -> str:
    """One line per check (id | title | requirement | final verdict | reason | evidence | earlier result),
    plus the document's details at the top."""
    final = state["summary"]["final_verdicts"]
    ratings = {r["precheck_id"]: r for r in state.get("review", [])}
    lines = []
    for r in state["checked_results"]:
        pid = r["precheck_id"]
        # As in memory.py: if the assessor corrected the verdict, use the assessor's reason
        corrected = ratings.get(pid, {}).get("correct_verdict")
        reason = ratings[pid].get("reason") if corrected else r["reason"]
        where = (f" Evidence: \"{r['evidence_quote']}\" ({r['location']})." if r.get("evidence_quote")
                 else f" Evidence: every row of {r['location']} checked by code, none breaking this check."
                 if r.get("evidence_by_table") else "")
        before = ""
        if r.get("history"):  # client memory: how this check went last time (most recent first)
            h = r["history"][0]
            before = f" Earlier submission {h['file_name']} ({h['reviewed_at']}): '{h['final_verdict']}'."
        lines.append(f"- {pid} | {r['title']} | PCI DSS {r['requirement']} | final verdict: {final[pid]} | "
                     f"reason: {reason}{where}{before}")
    c = state["classification"]
    return (f"Organisation: {c.get('organisation') or 'unknown'}\nDocument: {state['file_name']} "
            f"(type {state['doc_type']}, version {c.get('version') or 'not stated'}, "
            f"date {c.get('document_date') or 'not stated'})\nOverall status: {state['summary']['status']}\n"
            "Prechecks:\n" + "\n".join(lines))


def _guidance(state: PrecheckState) -> str:
    """The remediation playbook's entry for each check that didn't pass (data/remediation_playbook.yaml),
    so the report gives concrete fixes and example wording. Empty if the playbook isn't loaded."""
    entries = [vector_store.get_playbook_entry(pid) for pid in _issues(state)]
    return "\n\n".join(e["text"] for e in entries if e) or "(none)"


def _instructions(state: PrecheckState) -> str:
    """The user's formatting instructions, or a stated default when they left the box empty."""
    return state.get("report_instructions") or "(none: use a short markdown report with headings)"


# ---------- generate ----------

def generate_report(state: PrecheckState) -> dict:
    """GENERATE: the first draft. The rules below each prevent a problem seen or expected in testing
    (invented facts, missing issues, typographic hyphens in ids, signing as the client)."""
    prompt = (
        "Write a remediation report for the client who submitted this PCI DSS evidence document. "
        "It is read before the formal assessment, so the client can fix gaps first.\n"
        "Rules:\n"
        "- Use ONLY the facts below. Don't invent dates, names, numbers or requirements.\n"
        "- Cover every precheck whose final verdict is fail or insufficient: name its id, say what is missing "
        "and what the client should change or provide.\n"
        "- Mention the passed prechecks briefly. If an earlier submission is listed, say whether it is now fixed.\n"
        "- Don't mention the AI agent, assessor ratings or confidence scores.\n"
        "- Refer to prechecks by their exact ids with a plain hyphen (e.g. ISP-01).\n"
        "- For a sender name or signature use the placeholder [Your name]; the sender is not the client.\n"
        "- For each open issue, base the fix on the remediation guidance below (adapt the example wording).\n"
        "- Follow the user's formatting instructions exactly. Output markdown only.\n\n"
        f"User's instructions: {_instructions(state)}\n\nFacts:\n{_facts(state)}\n\n"
        f"Remediation guidance (playbook):\n{_guidance(state)}"
    )
    # Also reset the loop's bookkeeping, so a second report in the same thread starts from round 1
    return {"report_draft": ask_text(prompt), "report_checks": [], "report_revisions": 0}


# ---------- evaluate ----------

# What the LLM judge must return (structured output, like PrecheckAnswer in nodes.py)
class ReportCheck(BaseModel):
    follows_instructions: bool = Field(description="Does the report follow the user's formatting instructions?")
    covers_all_issues: bool = Field(description="Is every fail/insufficient precheck explained with a fix?")
    unsupported_claims: list[str] = Field(description="Statements not supported by the facts; empty if none")
    problems: list[str] = Field(description="Concrete things to fix, one per item; empty if the report is good")


# Typographic dashes -> plain "-". LLMs often write check ids with a non-breaking hyphen ("ISP‑01", U+2011)
# or another dash that looks the same. The code checks below compare ids as plain text, so without this
# "ISP‑01" wouldn't match "ISP-01": the check would count as missing from the report and trigger a needless
# revise step. Only the copy used for checking is changed; the report the client gets keeps its dashes.
_HYPHENS = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-"})


def _code_checks(state: PrecheckState, draft: str) -> list[str]:
    """Deterministic checks: free, instant and always the same answer. They cover what code can check
    exactly; the LLM judge covers what needs reading (tone, format, unsupported claims)."""
    draft = draft.translate(_HYPHENS)  # LLMs often write ids with typographic hyphens (ISP‑01)
    problems = []
    # 1. Every check that didn't pass must be mentioned
    missing = [pid for pid in _issues(state) if pid not in draft]
    if missing:
        problems.append(f"Precheck(s) {', '.join(missing)} did not pass but are not mentioned.")
    # 2. No invented check ids (set difference: ids in the draft that aren't in this review)
    known = set(state["summary"]["final_verdicts"])
    unknown = sorted(set(PRECHECK_ID.findall(draft)) - known)
    if unknown:
        problems.append(f"Precheck id(s) {', '.join(unknown)} are not part of this review.")
    # 3. If the user asked for a table, there must be a markdown table
    if re.search(r"\btable|tabular\b", state.get("report_instructions") or "", re.IGNORECASE):
        if not (TABLE_ROW.search(draft) and TABLE_RULE.search(draft)):
            problems.append("The instructions ask for a table, but the report has no markdown table.")
    return problems


def judge_report(state: PrecheckState, draft: str, model: str | None = None) -> tuple[ReportCheck, list[str]]:
    """The LLM judge alone: the same facts as the writer, plus the draft. Returns its answer and the problems it
    implies. model: REPORT_JUDGE_MODEL by default (scripts/calibrate_report_judge.py passes candidates)."""
    judge: ReportCheck = ask_structured(ReportCheck, (
        "You check a client remediation report before it is sent. Be strict but fair: list only real problems.\n"
        f"User's formatting instructions: {_instructions(state)}\n\nFacts the report must be based on:\n"
        f"{_facts(state)}\n\nReport:\n{draft}"
    ), model=model or REPORT_JUDGE_MODEL,
        # The chosen judge always on its own route; a candidate being calibrated on the run's route
        provider=REPORT_JUDGE_PROVIDER if (model or REPORT_JUDGE_MODEL) == REPORT_JUDGE_MODEL else None)
    problems = list(judge.problems)
    if judge.unsupported_claims:
        problems.append("Not supported by the facts: " + "; ".join(judge.unsupported_claims))
    # The judge said "doesn't follow the instructions" or "misses an issue" without saying why: still a problem
    if not judge.follows_instructions and not problems:
        problems.append("The report does not follow the user's formatting instructions.")
    if not judge.covers_all_issues and not problems:
        problems.append("The report does not explain every open issue with a fix.")
    return judge, problems


def evaluate_report(state: PrecheckState) -> dict:
    """EVALUATE: code checks + LLM judge, combined into one list of problems for this round."""
    draft = state["report_draft"]
    code_problems = _code_checks(state, draft)
    judge, judge_problems = judge_report(state, draft)
    # Append this round to the earlier rounds (kept so the app can show every round's problems)
    rounds = state.get("report_checks", [])
    return {"report_checks": rounds + [{"round": len(rounds) + 1, "code_problems": code_problems,
                                        "judge_problems": judge_problems, "judge": judge.model_dump(),
                                        "problems": code_problems + judge_problems}]}


def route_after_evaluate(state: PrecheckState) -> str:
    """The loop's exit: stop when the latest round found no problems OR the revision limit is reached
    (the limit guarantees the loop ends, even if the judge is never satisfied)."""
    latest = state["report_checks"][-1]  # [-1] = the last (most recent) round
    if not latest["problems"] or state.get("report_revisions", 0) >= MAX_REPORT_REVISIONS:
        return "finalize_report"
    return "revise_report"


# ---------- revise ----------

def revise_report(state: PrecheckState) -> dict:
    """REVISE: the LLM rewrites the draft, told exactly which problems to fix. graph.py then sends the
    new draft back to evaluate_report."""
    problems = "\n".join(f"- {p}" for p in state["report_checks"][-1]["problems"])
    prompt = (
        "Revise this client remediation report to fix the problems listed. Keep what is already correct. "
        "Use ONLY the facts below and follow the user's formatting instructions. Output the full revised "
        "report in markdown only.\n\n"
        f"User's instructions: {_instructions(state)}\n\nProblems to fix:\n{problems}\n\n"
        f"Facts:\n{_facts(state)}\n\nCurrent report:\n{state['report_draft']}"
    )
    return {"report_draft": ask_text(prompt), "report_revisions": state.get("report_revisions", 0) + 1}


# ---------- finalize ----------

def finalize_report(state: PrecheckState, config: RunnableConfig) -> dict:
    """The final report plus its quality record. If problems remain (the revision limit was reached),
    they're kept and shown as a warning, so a person can fix them."""
    remaining = state["report_checks"][-1]["problems"]
    # Output rail (components/guardrails.py): the report goes to the client, so no card numbers, no other
    # client's name and no internal assessor notes may be in it, whatever the LLM wrote
    organisation = (state.get("classification") or {}).get("organisation")
    safe = guardrails.check_output(state["report_draft"], organisation=organisation, audience="client")
    if safe["problems"]:
        guardrails.log_event("output_redacted", "redacted", thread_id=config["configurable"]["thread_id"],
                             detail={"where": "client_report", "problems": safe["problems"]})
    report = {
        "instructions": state.get("report_instructions") or "",
        "markdown": safe["text"],
        "redactions": safe["problems"],
        "revisions": state.get("report_revisions", 0),
        "rounds": state["report_checks"],
        "passed_quality_check": not remaining,  # True when the last round had no problems
        "remaining_problems": remaining,
    }
    # Saved on the run's row in Postgres too, not only in the graph state
    records.update_run(config["configurable"]["thread_id"], report=report)
    # Langfuse: how the quality loop went, on the review's session
    tracing.score(config["configurable"]["thread_id"], "report_quality_passed", 1 if not remaining else 0)
    tracing.score(config["configurable"]["thread_id"], "report_revisions", report["revisions"])
    return {"report": report}
