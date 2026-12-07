"""The regression investigation crew (CrewAI): when the evaluation got worse, find out WHY.

The release gate (release/readiness.py) already decides GO / NO-GO in code. What code can't do is explain a
regression: for each check that flipped from right to wrong, was the right passage retrieved, did the agent
judge it wrongly, or is the expected answer itself wrong? And which change caused it? That's investigation:
different evidence and tools per question, where several agents pay off (an earlier crew that re-checked
the gates didn't: ~40k tokens to reach, at best, the answer code already had).

    regression_case.json --> Retrieval Analyst ---+
    (release/regression.py)  Judgement Analyst ---+--> Lead Investigator --> RegressionReport
                             Change Analyst ------+    (cause + culprit per check, fixes)

- Each regressed check gets ONE retrieval ruling (Retrieval Analyst) and, only if retrieval was fine, ONE
  judgement ruling (Judgement Analyst). The lead investigator combines them and has no tools.
- Real runs: the Retrieval Analyst checks whether the evidence is in the review's own document with two MCP
  searches that cover each other's blind spot: find_text_in_review_documents (plain text, no embeddings, so it
  doesn't depend on the retriever under investigation) and search_review_documents (by meaning, for reworded
  evidence). Only when both miss is the ruling NOT_IN_DOCUMENT. And the Judgement Analyst reads the requirement with MCP
  search_pci_standard. Seeded scenarios use local stand-ins with the same names over the scenario's data.
- A guardrail (parse_report) makes the lead's answer a valid RegressionReport, or the task runs again.

CrewAI with MCP tools, and why only here: the review itself is a LangGraph graph (fixed steps, checkpoints,
people approving). A crew fits open-ended investigation, where specialists with their own narrow tools
(each analyst gets only the MCP tools it needs, through MCPServerAdapter's tool filter) work on one case.
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Literal, Tuple

import yaml

# Before CrewAI loads: no telemetry or trace upload, and no interactive "view your traces?" prompt (it waits
# for keyboard input, which a script or a scheduled job never gives)
for _var, _value in {"CREWAI_DISABLE_TELEMETRY": "true", "OTEL_SDK_DISABLED": "true", "CREWAI_TRACING_ENABLED": "false"}.items():
    os.environ.setdefault(_var, _value)

from crewai import LLM, Agent, Crew, Process, Task  # noqa: E402
from crewai.tools import tool  # noqa: E402
from dotenv import load_dotenv  # noqa: E402
from pydantic import BaseModel, Field  # noqa: E402

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))  # release/ is standard library only, so this venv can import it
load_dotenv(PROJECT / ".env")  # GROQ_API_KEY, PCI_MCP_TOKEN (variables already set win)

# Both on gpt-oss-120b: the smaller gpt-oss-20b kept returning empty answers from tool calls in this crew
# (it calls tools with arguments far more than a crew that only reads summaries). A case costs ~12k tokens,
# well inside one model's daily budget. Override either with these variables.
SPECIALIST_MODEL = os.getenv("REGRESSION_CREW_SPECIALIST_MODEL", "groq/openai/gpt-oss-120b")
LEAD_MODEL = os.getenv("REGRESSION_CREW_LEAD_MODEL", "groq/openai/gpt-oss-120b")
MAX_INVESTIGATED = 6  # regressed checks investigated in detail; more are listed only (token budget)
CAUSES = ["retrieval_miss", "wrong_judgement", "unclear_precheck", "answer_key_wrong", "noise"]


# ---------- what the lead investigator must return ----------

class CheckFinding(BaseModel):
    sample: str
    precheck_id: str
    cause: Literal["retrieval_miss", "wrong_judgement", "unclear_precheck", "answer_key_wrong", "noise"]
    culprit_file: str | None = Field(description="The changed file that caused it, e.g. config.py; null if none")
    explanation: str = Field(description="One or two sentences with the evidence")


class RegressionReport(BaseModel):
    summary: str = Field(description="Two or three sentences: what got worse and why")
    checks: list[CheckFinding]
    overall_cause: str = Field(description="The single most likely cause of the regression")
    fixes: list[str] = Field(description="What to change, most impactful first")
    confidence: Literal["high", "medium", "low"]


def parse_report(output) -> Tuple[bool, Any]:  # CrewAI checks this exact annotation
    """Guardrail: the lead's answer must be a valid RegressionReport (JSON), or the task runs again with the
    error. Used instead of output_pydantic, whose structured-output call Groq's strict tool checking rejects."""
    raw = output.raw.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start < 0 or end < 0:
        return False, "Answer with ONE JSON object only, no other text."
    try:
        return True, RegressionReport.model_validate_json(raw[start:end + 1]).model_dump_json()
    except Exception as e:  # noqa: BLE001  (pydantic's message says which field is wrong)
        return False, f"The JSON doesn't match the required format: {str(e)[:500]}"


# ---------- tools over the case ----------
# Groq checks tool calls strictly. Two quirks shape the signatures:
# - a tool with NO parameters is rejected (CrewAI sends "required" without "properties"), so those tools take
#   an unused `note`;
# - the schema sent marks EVERY parameter required, defaults or not, so tools with real parameters get no
#   optional ones: a model that leaves one out gets its call rejected.

CASE: dict = {}


def _dump(obj) -> str:
    return json.dumps(obj, separators=(",", ":"), default=str)


def _regressions() -> list[dict]:
    return CASE["regressions"][:MAX_INVESTIGATED]


@tool("read_case_overview")
def read_case_overview(note: str = "") -> str:
    """What is compared (current vs baseline), the scores, and the list of regressed checks (sample, precheck,
    expected verdict, verdict before and now, whether retrieval hit before and now), plus fixes and checks still wrong."""
    regs = [{k: r[k] for k in ("sample", "precheck_id", "expected", "got_before", "got_now",
                               "retrieval_hit_before", "retrieval_hit_now")} for r in _regressions()]
    return _dump({"current": CASE["current"], "baseline": CASE["baseline"], "compared": CASE["compared"],
                  "regressions": regs, "more_regressions_not_investigated": max(0, len(CASE["regressions"]) - MAX_INVESTIGATED),
                  "fixes": CASE["fixes"], "still_wrong": CASE["still_wrong"]})


@tool("read_regression")
def read_regression(sample: str, precheck_id: str) -> str:
    """Everything about one regressed check: expected verdict, the agent's verdict and reason before and now, the
    phrase the right evidence contains, the review's thread_id, and the passages the agent was given now and before."""
    for r in _regressions():
        if r["sample"] == sample and r["precheck_id"] == precheck_id:
            return _dump(r)
    return f"No investigated regression for {sample} / {precheck_id}. Use read_case_overview for the list."


@tool("read_precheck")
def read_precheck(precheck_id: str) -> str:
    """A precheck's definition from the catalog: requirement, question and pass criteria."""
    catalog = yaml.safe_load((PROJECT / "data" / "prechecks.yaml").read_text(encoding="utf-8"))
    checks = list(catalog.get("common_checks", []))
    for doc_type in catalog.get("document_types", []):
        checks += doc_type.get("checks", [])
    found = next((c for c in checks if c.get("id") == precheck_id), None)
    return _dump(found) if found else f"No precheck {precheck_id} in the catalog."


@tool("read_code_diffs")
def read_code_diffs(note: str = "") -> str:
    """Unified diffs of the verdict-affecting files (prompts, chunking, retrieval, config, catalog) between the
    baseline and the current release. A "_note" key means no diff is available."""
    return _dump(CASE["code_diffs"])


# Stand-ins for the MCP tools in seeded scenarios: same names and arguments, over the scenario's own data
# (the real MCP server would answer from the real database, not the scenario)
@tool("search_review_documents")
def local_search_review_documents(thread_id: str, query: str) -> str:
    """Search one review's uploaded document(s) for a phrase or topic. Returns the matching passages with locations."""
    chunks = CASE.get("document_chunks", {}).get(thread_id, [])
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 3]
    scored = sorted(chunks, key=lambda c: -sum(w in c["text"].lower() for w in words))
    hits = [c for c in scored if any(w in c["text"].lower() for w in words)][:3]
    return "\n".join(f"[{i}] {c['location']}: {c['text']}" for i, c in enumerate(hits, 1)) or "Nothing found."


@tool("find_text_in_review_documents")
def local_find_text_in_review_documents(thread_id: str, text: str) -> str:
    """Plain text search (no embeddings) in one review's uploaded document(s): the passages containing EVERY word
    given, any case. Use it to confirm whether something is in the document at all."""
    words = list(dict.fromkeys(re.findall(r"\w+", text.lower())))
    hits = [c for c in CASE.get("document_chunks", {}).get(thread_id, [])
            if words and all(w in c["text"].lower() for w in words)][:3]
    return ("\n".join(f"[{i}] {c['location']}: {c['text']}" for i, c in enumerate(hits, 1))
            or f"Not found: no passage of this review contains all of: {', '.join(words)}.")


@tool("search_pci_standard")
def local_search_pci_standard(query: str, requirement: str) -> str:
    """Search the PCI DSS v4.0.1 standard, optionally inside one requirement number."""
    texts = CASE.get("standard", {})
    return texts.get(requirement) or next(iter(texts.values()), "Nothing found.")


# ---------- MCP servers from the project's .mcp.json ----------

def _expand(value: str) -> str:
    return re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), ""), value)


def pci_mcp_params() -> dict | None:
    """The project's MCP server (HTTP + token) from .mcp.json, or None if PCI_MCP_TOKEN isn't set."""
    s = json.loads((PROJECT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["pci-precheck"]
    if any(not os.getenv(v) for v in re.findall(r"\$\{(\w+)\}", json.dumps(s))):
        print("  [MCP: skipping 'pci-precheck': PCI_MCP_TOKEN not set]")
        return None
    return {"url": _expand(s["url"]), "transport": "streamable-http",
            "headers": {k: _expand(v) for k, v in s.get("headers", {}).items()}}


# ---------- the crew ----------

def make_llm(model: str, max_tokens: int) -> LLM:
    """temperature 0; reasoning_effort only for gpt-oss models (others don't take it). num_retries: on Groq's
    per-minute limit (8,000 tokens) LiteLLM waits and retries instead of failing the whole investigation."""
    extra = {"reasoning_effort": "low"} if "gpt-oss" in model else {}
    return LLM(model=model, temperature=0, max_tokens=max_tokens, num_retries=8, **extra)


def build_crew(case: dict, mcp_tools: list | None = None, verbose: bool = False) -> Crew:
    CASE.clear()
    CASE.update(case)
    by_name = {t.name: t for t in (mcp_tools or [])}
    search_docs = by_name.get("search_review_documents", local_search_review_documents)
    find_text = by_name.get("find_text_in_review_documents", local_find_text_in_review_documents)
    search_std = by_name.get("search_pci_standard", local_search_pci_standard)
    # reasoning_effort low: gpt-oss "thinks" before answering; comparing passages with a phrase doesn't need much
    analyst_llm = make_llm(SPECIALIST_MODEL, 3000)
    lead_llm = make_llm(LEAD_MODEL, 4000)
    common = dict(llm=analyst_llm, max_iter=6, allow_delegation=False, verbose=verbose)
    checks = ", ".join(f"{r['sample']} / {r['precheck_id']}" for r in _regressions()) or "none"
    numbered = "\n".join(f"{i}. {r['sample']} / {r['precheck_id']}" for i, r in enumerate(_regressions(), 1))
    n = len(_regressions())

    retrieval = Agent(role="Retrieval Analyst",
                      goal="For each regressed check, decide whether the agent was given the right evidence",
                      backstory="You debug retrieval-augmented systems. A wrong answer often starts with the wrong "
                                "passages: you compare what was retrieved with what should have been, and check whether "
                                "the right passage exists in the document at all.",
                      tools=[read_case_overview, read_regression, find_text, search_docs], **common)
    judgement = Agent(role="Judgement Analyst",
                      goal="For each regressed check that had the right evidence, decide why the verdict is wrong",
                      backstory="You review compliance decisions against PCI DSS. You can tell an agent that misjudged "
                                "good evidence from a precheck whose wording invites the mistake, and from an answer key "
                                "that expects the wrong verdict.",
                      tools=[read_case_overview, read_regression, read_precheck, search_std], **common)
    change = Agent(role="Change Analyst",
                   goal="Link the code and configuration changes to the kinds of failures they can cause",
                   backstory="You read diffs of prompts, chunking, retrieval settings and the precheck catalog, and know "
                             "which change makes retrieval worse and which changes how the model judges.",
                   tools=[read_case_overview, read_code_diffs], **common)
    lead = Agent(role="Lead Investigator",
                 goal="Explain the regression: a cause and culprit per check, the overall cause, and the fixes",
                 backstory="You combine your analysts' findings, trust each one only on its own question, and never "
                           "claim a cause the evidence doesn't support.",
                 tools=[], **{**common, "llm": lead_llm})  # no tools: it decides from the reports

    t_retrieval = Task(
        description=f"There are {n} regressed checks:\n{numbered}\nFor EACH of the {n}: call read_regression, then decide "
                    "RETRIEVAL_OK if one of "
                    "the passages retrieved now contains the evidence described by evidence_should_contain (the same "
                    "facts; wording may differ). If not, find out whether the evidence is in the document at all: first "
                    "find_text_in_review_documents (thread_id, a few distinctive words of the evidence phrase: a plain "
                    "text search that doesn't use the retriever being investigated); if that finds nothing, "
                    "search_review_documents (thread_id, the evidence phrase) in case the document words it differently. "
                    "RETRIEVAL_MISS if either finds the evidence (say where, which search found it, and whether it was "
                    "among the passages retrieved before). NOT_IN_DOCUMENT only if BOTH find nothing (then retrieval "
                    "isn't the problem: the expected answer may be).",
        expected_output=f"Exactly {n} lines, one per numbered check, none skipped: sample / precheck_id: RETRIEVAL_OK, "
                        "RETRIEVAL_MISS or NOT_IN_DOCUMENT, and the evidence (for NOT_IN_DOCUMENT: both searches "
                        "and what they returned).",
        agent=retrieval)
    t_judgement = Task(
        description=f"There are {n} regressed checks:\n{numbered}\nGo through ALL {n}, in order. For a check the "
                    "Retrieval Analyst marked RETRIEVAL_MISS, write SKIP (retrieval). For every other check (RETRIEVAL_OK, "
                    "or NOT_IN_DOCUMENT: the evidence the answer key expects doesn't exist): read_regression and "
                    "read_precheck, then decide WRONG_JUDGEMENT (the passages meet the pass criteria and the agent still "
                    "got it wrong), UNCLEAR_PRECHECK (the pass criteria are ambiguous enough to explain the answer), or "
                    "ANSWER_KEY_WRONG (the agent's verdict is actually right: the document does not meet the criteria, so "
                    "the expected verdict is wrong). Compare the agent's reason before and now. Use search_pci_standard "
                    "if the requirement itself matters.",
        expected_output=f"Exactly {n} lines, one per numbered check, none skipped: sample / precheck_id: SKIP (retrieval), "
                        "WRONG_JUDGEMENT, UNCLEAR_PRECHECK or ANSWER_KEY_WRONG, and why.",
        agent=judgement, context=[t_retrieval])
    t_change = Task(
        description="Read the code diffs. For each changed file, say what changed and which kind of failure it can cause: "
                    "retrieval (chunk size, top-k, retrieval queries, embeddings, search type) or judgement (prompt "
                    "rules, pass criteria, model settings). If no diff is available, say so: culprits are then unknown.",
        expected_output="One line per changed file: file: what changed -> retrieval or judgement effect.",
        agent=change)
    t_lead = Task(
        description=f"Regressed checks: {checks}. Combine the three reports. Per check, the cause is: retrieval_miss if the "
                    "Retrieval Analyst said RETRIEVAL_MISS; otherwise the Judgement Analyst's category (wrong_judgement, "
                    "unclear_precheck, answer_key_wrong); noise only if nothing explains the flip. The culprit_file is the "
                    "changed file the Change Analyst links to THAT kind of failure (retrieval -> a retrieval change, "
                    "judgement -> a prompt or criteria change); null for answer_key_wrong or when no diff is available. "
                    "Then the overall cause and the fixes (for answer_key_wrong: correct samples/expected.json). "
                    "Never state a fact the reports don't show.",
        expected_output="ONE JSON object and nothing else, with exactly these keys: summary (string), checks (list of "
                        "{sample, precheck_id, cause, culprit_file, explanation}; cause one of " + ", ".join(CAUSES) +
                        "), overall_cause (string), fixes (list of strings), confidence (high, medium or low).",
        agent=lead, context=[t_retrieval, t_judgement, t_change],
        guardrail=parse_report, guardrail_max_retries=2)
    return Crew(agents=[retrieval, judgement, change, lead], tasks=[t_retrieval, t_judgement, t_change, t_lead],
                process=Process.sequential, verbose=verbose)


def report_markdown(report: RegressionReport, case: dict) -> str:
    lines = [f"# Regression investigation: {case['current']}", "", f"Compared with {case['baseline']}.", "",
             report.summary, "", f"**Overall cause:** {report.overall_cause} (confidence: {report.confidence})", "",
             "| Sample | Precheck | Cause | Culprit | Explanation |", "|---|---|---|---|---|"]
    lines += [f"| {c.sample} | {c.precheck_id} | {c.cause} | {c.culprit_file or '-'} | {c.explanation} |" for c in report.checks]
    lines += ["", "**Fixes:**", *[f"{i}. {f}" for i, f in enumerate(report.fixes, 1)]]
    return "\n".join(lines) + "\n"
