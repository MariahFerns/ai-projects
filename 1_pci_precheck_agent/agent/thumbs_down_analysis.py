"""Thumbs-down analysis: every day, check each 👎 from the day before, the way an analyst would by hand.

For each 👎 an agent (LangChain create_agent) investigates:
    - what the precheck LLM actually saw and answered      -> get_llm_trace (Langfuse) / the feedback row
    - what the client's documents really say                -> search_review_documents (PGVector)
    - what the precheck asks for                            -> get_precheck_definition (catalog)
    - known ways the agent goes wrong and how to fix them   -> search_playbook ("runbooks" RAG)
    - what PCI DSS requires                                 -> search_pci_standard
and returns a structured ThumbsDownAnalysis: is the 👎 justified, the root cause, why the LLM answered that
way, the evidence, and ONE recommended fix. A person then approves or rejects each fix (app page
"Thumbs-down analysis"); nothing changes the agent without that approval.

The day's run is a LangGraph batch graph (map-reduce, like the review graph):
    load_downvotes -> analyse_downvote x N (Send) -> summarise_day -> write_report
Results go to the thumbs_down_analyses table (dashboards), an HTML report, and Langfuse (a
thumbs_down_justified score on each original review's session).

Deliberately does not import agent/nodes.py (which loads Docling), so it runs in the slim scheduler container.
"""

import operator
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from typing import Annotated, Literal, Optional, TypedDict

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware, ModelRetryMiddleware, ToolCallLimitMiddleware
from langchain.agents.structured_output import ToolStrategy
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import HumanMessage
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field

from agent.chat import search_pci_standard  # the same standard-search tool the chat uses
from agent.limits import TokenBudgetMiddleware
from agent.llm import ask_text, retryable_model_error
from components import html_reports, tracing, vector_store
from components.catalog import load_catalog
from config import ANALYSIS_TOKEN_BUDGET, ANALYSIS_TOOL_CALL_LIMIT, CHAT_SEARCH_K, llm
from storage import pg_records as records

ROOT_CAUSES = ["retrieval_miss", "wrong_judgement", "quote_check", "bad_text_extraction", "unclear_precheck",
               "assessor_error"]
FIX_TYPES = ["add_correction", "reword_retrieval_query", "change_pass_criteria", "add_training_pair",
             "improve_extraction", "no_action"]


# ---------- the structured result the agent must return ----------

class RecommendedFix(BaseModel):
    type: Literal["add_correction", "reword_retrieval_query", "change_pass_criteria", "add_training_pair",
                  "improve_extraction", "no_action"]
    details: str = Field(description="What to change and why, in one or two sentences")
    proposed_text: Optional[str] = Field(None, description="Exact text to use: the correction for future prompts, "
                                                           "the new retrieval query, or the new pass criteria")


class ThumbsDownAnalysis(BaseModel):
    thumbs_down_justified: Literal["yes", "no", "partly"] = Field(
        description="Is the assessor's 👎 right, judged against the documents and the pass criteria?")
    root_cause: Literal["retrieval_miss", "wrong_judgement", "quote_check", "bad_text_extraction",
                        "unclear_precheck", "assessor_error"]
    why_llm_answered: str = Field(description="Why the precheck LLM gave its answer, based on what it saw")
    evidence: str = Field(description="Quote(s) with file and location that support this conclusion")
    right_passage_chunk_id: Optional[str] = Field(
        None, description="chunk_id of the passage that answers the precheck, if one exists in the documents")
    right_passage_was_retrieved: bool = Field(description="Was that passage among the chunks the LLM was given?")
    recommended_fix: RecommendedFix
    confidence: float = Field(description="0 to 1: how sure you are of this analysis")


@dataclass
class AnalysisContext:
    """Which 👎 the agent is looking at (given by the code, not chosen by the LLM)."""
    thread_id: str
    precheck_id: str


# ---------- tools ----------

def _check_generations(client, thread_id: str, precheck_id: str) -> list:
    """Every successful LLM call made for this check in the review's session, oldest first.

    A check can have more than one: the quote-repair call (its prompt is the first prompt plus a request),
    or the whole check run again when a failed job step was retried. The verdict the assessor rated came from
    the LAST one, so the order matters, and the API's order isn't documented: sort by start time. Calls that
    errored (a 429, a rejected tool call that ask_structured then retried) answered nothing and are left out."""
    # Every precheck prompt has the line "Precheck {id} (PCI DSS {requirement}): {question}" (nodes.run_precheck).
    # Match only up to the "(": the trace is the MASKED text, and the personal-data mask sometimes reads "DSS" as a
    # name ("PCI <PERSON> 1.3.1", seen 2026-12-22), so a longer marker misses. The "(" still keeps AC-0 off AC-02.
    marker = f"Precheck {precheck_id} ("
    found, cursor = [], None
    for _ in range(5):  # pages of 1000; a review makes tens of LLM calls, so one page is the norm
        page = client.api.observations.get_many(session_id=thread_id, type="GENERATION", limit=1000,
                                                fields="core,basic,io", cursor=cursor)
        found += [g for g in page.data if marker in str(g.input) and g.level != "ERROR"]
        cursor = page.meta.cursor
        if not cursor:
            break
    return sorted(found, key=lambda g: g.start_time)


@tool
def get_llm_trace(runtime: ToolRuntime[AnalysisContext]) -> str:
    """The exact prompt the precheck LLM received for this check (precheck, pass criteria, corrections, PCI DSS
    text, document excerpts) and the answer it gave, from the Langfuse trace of the review."""
    client = tracing.get_langfuse()
    if client is None:
        return "Tracing was off: use the retrieved chunks listed in the task instead."
    calls = _check_generations(client, runtime.context.thread_id, runtime.context.precheck_id)
    if not calls:
        return "No trace found for this check (the review may predate tracing): use the retrieved chunks in the task."
    last = calls[-1]  # its input is the masked text as stored in Langfuse (tracing.get_langfuse's mask)
    text = f"PROMPT (truncated to 6000 characters):\n{str(last.input)[:6000]}\n\nANSWER:\n{str(last.output)[:1500]}"
    if len(calls) > 1:  # say so, and show what the earlier calls answered (e.g. the pass without a quote)
        earlier = "\n".join(f"- {g.start_time:%H:%M:%S}: {str(g.output)[:300]}" for g in calls[:-1])
        text = (f"This check had {len(calls)} LLM calls in this review (a quote repair, or a retried step). Shown: "
                f"the LAST one, whose answer the review kept. Earlier answers:\n{earlier}\n\n{text}")
    return text


@tool
def search_review_documents(query: str, runtime: ToolRuntime[AnalysisContext]) -> str:
    """Search ALL of this review's documents (not only the chunks the LLM was given). Use it to check the
    assessor's claim and to find the passage that really answers the precheck."""
    chunks = vector_store.search_evidence(runtime.context.thread_id, query, CHAT_SEARCH_K + 2)
    return "\n\n".join(f"[{c['chunk_id']}, {c['location']}]\n{c['text']}" for c in chunks) or "Nothing found."


@tool
def get_precheck_definition(runtime: ToolRuntime[AnalysisContext]) -> str:
    """The precheck's question, pass criteria and the query used to retrieve chunks for it."""
    catalog = load_catalog()
    checks = catalog["common_checks"] + [c for t in catalog["document_types"] for c in t["checks"]]
    c = next((c for c in checks if c["id"] == runtime.context.precheck_id), None)
    if not c:
        return "Unknown precheck."
    return (f"{c['id']} ({c['title']}, PCI DSS {c['requirement']})\nQuestion: {c['question']}\n"
            f"Pass criteria: {c['pass_criteria']}\nRetrieval query: {c['retrieval_query']}")


@tool
def search_playbook(query: str) -> str:
    """Search the remediation playbook: known agent failure patterns (symptoms, how to confirm, usual fix)
    and per-precheck guidance on good evidence and common gaps."""
    entries = vector_store.search_playbook(query, 4)
    return "\n\n".join(e["text"] for e in entries) or "Nothing found."


TOOLS = [get_llm_trace, search_review_documents, get_precheck_definition, search_playbook, search_pci_standard]

INSTRUCTIONS = """You analyse a thumbs-down (👎) that a PCI DSS assessor gave to an automated precheck answer,
the way an experienced analyst would. Investigate before concluding:
1. get_llm_trace: what the precheck LLM saw and answered. get_precheck_definition: what the check requires.
2. search_review_documents: check the assessor's claim against the documents yourself, and find the passage
   that really answers the check. Note whether that passage was among the chunks the LLM was given.
3. search_playbook: match the case to a known failure pattern and its usual fix.
Then decide: is the 👎 justified (the assessor can be wrong too), the root cause, why the LLM answered as it
did, the evidence (quotes with file and location), and ONE recommended fix with exact proposed text.
The 👎 is about the verdict SHOWN TO THE ASSESSOR (given in the task). It is justified when that verdict is
wrong according to the documents and the pass criteria, even if the LLM's raw answer in the trace was right
(code checks run after the LLM and can change its verdict).
Root causes: retrieval_miss (the right passage wasn't retrieved), wrong_judgement (right passage, wrong
verdict), quote_check (a correct pass was downgraded because its quote didn't match), bad_text_extraction,
unclear_precheck, assessor_error (the 👎 is not justified).
Don't recommend a correction when the 👎 isn't justified or the problem is retrieval; corrections change
future prompts for every client."""


def analysis_middleware() -> list:
    """Retries and limits for one analysis (also used by scripts/test_agent_limits.py with a fake model)."""
    return [ModelRetryMiddleware(max_retries=3, retry_on=retryable_model_error, initial_delay=2.0),
            ModelCallLimitMiddleware(run_limit=10),
            # A limit per tool, not one for all: the final ThumbsDownAnalysis is itself a tool call
            # (ToolStrategy), and a shared limit could block the answer
            *[ToolCallLimitMiddleware(tool_name=t.name, run_limit=ANALYSIS_TOOL_CALL_LIMIT, exit_behavior="continue")
              for t in TOOLS],
            TokenBudgetMiddleware(ANALYSIS_TOKEN_BUDGET)]


@lru_cache(maxsize=1)
def get_analysis_agent():
    """The per-👎 investigator. No checkpointer: each analysis is one self-contained run."""
    return create_agent(
        model=llm,
        tools=TOOLS,
        system_prompt=INSTRUCTIONS,
        context_schema=AnalysisContext,
        # The agent must finish with a ThumbsDownAnalysis. ToolStrategy delivers it as a final tool call;
        # the default (the provider's JSON mode) fails on Groq, which can't combine JSON mode with tools.
        response_format=ToolStrategy(ThumbsDownAnalysis),
        middleware=analysis_middleware(),
    )


def _task_text(f: dict) -> str:
    """The 👎 as the agent's task: what the agent answered, what it was given, what the assessor said."""
    retrieved = "\n".join(f"- [{c['chunk_id']}, {c['location']}] {c['text'][:300]}" for c in f["retrieved"] or [])
    passage = f["correct_passage"]
    # The verdict the assessor rated can differ from the LLM's raw answer in the trace: the code's quote check
    # turns a "pass" whose quote isn't found in the document into "insufficient". Say so explicitly.
    downgraded = (f["llm_reason"] or "").startswith("Evidence quote was not found")
    note = ("\nNOTE: the LLM itself answered PASS, but its quote didn't match the document text, so the code's quote "
            "check downgraded it to 'insufficient' before the assessor saw it (playbook FP-QUOTE-CHECK).\n"
            if downgraded else "")
    return (
        f"Review {f['thread_id']}, file(s) {f['file_name']} (type {f['doc_type']}).\n"
        f"Precheck {f['precheck_id']} (PCI DSS {f['requirement']}).\n\n"
        f"Verdict SHOWN TO THE ASSESSOR (what the 👎 is about): {f['llm_verdict']}. Reason: {f['llm_reason']}\n{note}"
        f"Its evidence quote: {f['evidence_quote'] or '(none)'}\n"
        f"Chunks it was given (retrieval query: {f['query']}):\n{retrieved}\n\n"
        f"The assessor gave 👎. Correct verdict per the assessor: {f['correct_verdict']}. "
        f"Cause chosen: {f['cause']}. Reason: {f['assessor_reason']}\n"
        f"Passage the assessor pointed to: {(passage or {}).get('chunk_id', '(none)')} "
        f"{(passage or {}).get('text', '')[:300]}"
    )


# ---------- the batch graph ----------

class DayState(TypedDict, total=False):
    day: date
    downvotes: list[dict]
    analyses: Annotated[list[dict], operator.add]  # reducer: the parallel analyses are collected here
    summary: dict
    playbook_edits: list[dict]
    report_path: str


def load_downvotes(state: DayState) -> dict:
    return {"downvotes": records.downvotes_for(state["day"])}


def dispatch(state: DayState) -> list[Send] | str:
    if not state["downvotes"]:
        return "summarise_day"  # nothing to analyse: still write an (empty) report
    return [Send("analyse_downvote", {"day": state["day"], "feedback": f}) for f in state["downvotes"]]


def analyse_downvote(task: dict) -> dict:
    """One 👎: run the investigator agent, store its analysis, score the original review in Langfuse."""
    f = task["feedback"]
    try:
        result = get_analysis_agent().invoke(
            {"messages": [HumanMessage(_task_text(f))]},
            context=AnalysisContext(thread_id=f["thread_id"], precheck_id=f["precheck_id"]),
        )
        if "structured_response" not in result:  # stopped by a limit before it answered
            raise RuntimeError(f"the agent stopped without an answer ({result['messages'][-1].content[:200]})")
        result = result["structured_response"].model_dump()
    except Exception as exc:  # one failed analysis must not stop the others; mark it clearly as failed
        result = {"thumbs_down_justified": "unknown", "root_cause": "analysis_failed",
                  "why_llm_answered": f"The analysis could not be completed: {exc}", "evidence": "",
                  "right_passage_chunk_id": None, "right_passage_was_retrieved": False, "confidence": 0.0,
                  "recommended_fix": {"type": "no_action", "details": "Analyse by hand.", "proposed_text": None}}
    records.save_thumbs_down_analysis(f, task["day"], result)
    score = {"yes": 1, "partly": 0.5, "no": 0}.get(result["thumbs_down_justified"])
    if score is not None:  # no score for a failed analysis
        tracing.score(f["thread_id"], "thumbs_down_justified", score, comment=f"{f['precheck_id']}: {result['root_cause']}")
    return {"analyses": [{**result, "feedback_id": f["id"], "precheck_id": f["precheck_id"]}]}


def summarise_day(state: DayState) -> dict:
    """REDUCE: the day's totals and a short written overview for the report."""
    analyses = state.get("analyses", [])
    count = lambda key: {v: sum(a[key] == v for a in analyses) for v in sorted({a[key] for a in analyses})}
    summary = {"total": len(analyses), "justified": count("thumbs_down_justified"), "root_causes": count("root_cause"),
               "fix_types": {v: sum(a["recommended_fix"]["type"] == v for a in analyses)
                             for v in sorted({a["recommended_fix"]["type"] for a in analyses})},
               "overview": "No thumbs-down were given on this day."}
    if analyses:
        lines = "\n".join(f"- {a['precheck_id']}: justified={a['thumbs_down_justified']}, cause={a['root_cause']}, "
                          f"fix={a['recommended_fix']['type']}: {a['recommended_fix']['details']}" for a in analyses)
        failed = sum(a["root_cause"] == "analysis_failed" for a in analyses)
        if failed == len(analyses):
            summary["overview"] = f"All {failed} analyses failed (see each card for the error); analyse these by hand."
            return {"summary": summary}
        summary["overview"] = ask_text(
            f"Write a 3-4 sentence overview for a QA lead of the thumbs-down analysis for {state['day']:%d %B %Y} "
            "(an automated PCI DSS precheck agent): how many 👎 were justified, the main root causes, and the most "
            "important actions. Plain prose, no lists, no headings. Refer to the day by its date."
            + (f" {failed} analyses failed (cause analysis_failed): say they need manual review." if failed else "")
            + f"\n\nAnalyses:\n{lines}")
    return {"summary": summary}


def propose_playbook_edits(state: DayState) -> dict:
    """The playbook as a wiki (agent/playbook_wiki.py): one LLM call proposes edits to the failure patterns from
    the day's justified 👎; code checks them, and they wait for a lead. A failure here never stops the report."""
    from agent import playbook_wiki

    try:
        kept, dropped = playbook_wiki.propose(state["day"], state.get("analyses", []))
    except Exception as exc:  # optional step: the day's report still gets written
        return {"playbook_edits": [], "summary": {**state["summary"], "playbook_edits_error": str(exc)}}
    edits = [e.model_dump() for e in kept]
    records.save_playbook_edits(state["day"], edits)
    return {"playbook_edits": edits, "summary": {**state["summary"], "playbook_edits_proposed": len(edits),
                                                 "playbook_edits_dropped": dropped}}


def write_report(state: DayState) -> dict:
    """Renders the day's HTML report from what's stored (so approvals made later show on a re-render)."""
    path = html_reports.write_thumbs_down_report(state["day"], records.thumbs_down_analyses(state["day"]),
                                                 state["summary"])
    return {"report_path": str(path)}


@lru_cache(maxsize=1)
def build_day_graph():
    g = StateGraph(DayState)
    g.add_node("load_downvotes", load_downvotes)
    g.add_node("analyse_downvote", analyse_downvote)
    g.add_node("summarise_day", summarise_day)
    g.add_node("propose_playbook_edits", propose_playbook_edits)
    g.add_node("write_report", write_report)
    g.add_edge(START, "load_downvotes")
    g.add_conditional_edges("load_downvotes", dispatch, ["analyse_downvote", "summarise_day"])  # map
    g.add_edge("analyse_downvote", "summarise_day")  # reduce: waits for every analysis
    g.add_edge("summarise_day", "propose_playbook_edits")
    g.add_edge("propose_playbook_edits", "write_report")
    g.add_edge("write_report", END)
    return g.compile()


def analyse_day(day: date) -> dict:
    """Analyses every 👎 given on `day`. Returns the final state (summary, analyses, report_path)."""
    config = tracing.run_config(f"thumbs-down-analysis-{day}", source="thumbs_down_analysis",
                                run_name="thumbs_down_analysis")
    result = build_day_graph().invoke({"day": day}, config)
    tracing.flush()
    return result
