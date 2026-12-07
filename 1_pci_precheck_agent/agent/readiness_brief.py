"""Client readiness brief: plan -> research -> reflect, as a LangGraph graph.

Before a client's next assessment, an assessor wants to know where that client keeps falling short, what the
standard expects there, and what to ask for. That's research with an unknown number of steps, which is what
the plan-and-execute pattern is for:

    plan        the LLM picks 2-4 focus areas (requirement + why) from the client's history: the checks that
                didn't pass in their earlier reviews (GraphRAG, components/graph_rag.repeat_failures)
    research    one parallel task per area (Send): the requirement's graph context (related requirements,
                the prechecks that test it), the standard's text (RAG) and the remediation playbook, turned
                into one finding with its sources
    reflect     a critic checks that every planned area has a finding, that every finding names its sources,
                and that nothing is claimed without one. Problems go back to research ONCE (bounded loop)
    finalize    the brief: findings + an overall summary

Different from the client report's reflection loop (agent/report.py): there the steps are known (write,
check, revise); here the PLAN decides how many research steps run and about what.
"""

import operator
from typing import Annotated, Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send
from pydantic import BaseModel, Field

from agent.llm import ask_structured
from components import graph_rag, vector_store

MAX_AREAS = 4
MAX_REFLECTIONS = 1


class FocusArea(BaseModel):
    requirement: str = Field(description="A PCI DSS requirement number, e.g. 12.10.1")
    why: str = Field(description="Why this area matters for this client, from their history")


class Plan(BaseModel):
    areas: list[FocusArea] = Field(description=f"2 to {MAX_AREAS} focus areas, most important first")


class Finding(BaseModel):
    requirement: str
    what_went_wrong: str = Field(description="What this client's evidence lacked before (from their history)")
    what_good_looks_like: str = Field(description="What evidence that passes contains, per the standard and playbook")
    ask_the_client: str = Field(description="What to ask the client to prepare, in one or two sentences")
    sources: list[str] = Field(description="Where each claim comes from, e.g. 'PCI DSS 12.10.1, page 300', 'playbook IRP-01'")


class Review(BaseModel):
    ok: bool = Field(description="True if every area is covered and every finding is backed by its sources")
    redo: list[str] = Field(description="Requirement numbers whose finding must be researched again (empty if ok)")
    notes: str = Field(description="What's wrong, or 'none'")


class BriefState(TypedDict, total=False):
    client: str
    history: list[dict]
    areas: list[dict]
    findings: Annotated[list[dict], operator.add]  # parallel research tasks add their findings
    reflections: int
    review: dict
    brief: dict


class AreaTask(TypedDict):
    client: str
    area: dict
    history: list[dict]
    feedback: Optional[str]


def plan(state: BriefState) -> dict:
    history = graph_rag.repeat_failures(client=state["client"], min_reviews=1)
    if not history:
        return {"history": [], "areas": []}
    lines = "\n".join(f"- {h['precheck']} (PCI DSS {h['requirement'] or 'general'}): didn't pass in "
                      f"{h['reviews_not_passed']} review(s)" for h in history[:20])
    result = ask_structured(Plan, f"You prepare a PCI DSS assessor for a client's next assessment.\nClient: "
                                  f"{state['client']}\nChecks that didn't pass in their earlier evidence reviews:\n{lines}\n\n"
                                  f"Pick 2 to {MAX_AREAS} focus areas: the requirements behind the most frequent or most "
                                  "serious gaps. Use requirement numbers from the list.")
    return {"history": history, "areas": [a.model_dump() for a in result.areas[:MAX_AREAS]], "reflections": 0}


def dispatch(state: BriefState) -> list[Send] | str:
    if not state.get("areas"):
        return "finalize"
    redo = set((state.get("review") or {}).get("redo", []))
    areas = [a for a in state["areas"] if not redo or a["requirement"] in redo]
    return [Send("research", {"client": state["client"], "area": a, "history": state.get("history", []),
                              "feedback": (state.get("review") or {}).get("notes") if redo else None}) for a in areas]


def research(task: AreaTask) -> dict:
    """One focus area: graph context + the standard's text + the playbook -> one finding with sources."""
    number = task["area"]["requirement"]
    graph_text = graph_rag.requirement_context(number)
    section = ".".join(number.split(".")[:2])
    standard = vector_store.search_standard(f"PCI DSS requirement {number} {task['area']['why']}", section, 3)
    checks = [c["id"] for c in graph_rag.prechecks_for(number)]
    playbook = [e["text"] for cid in checks[:2] for e in vector_store.search_playbook(task["area"]["why"], 1, precheck_id=cid)]
    past = [h for h in task["history"] if h["requirement"] and h["requirement"].startswith(section)]
    prompt = (
        f"Client: {task['client']}. Focus area: PCI DSS {number}. Why: {task['area']['why']}\n\n"
        f"How this requirement connects (requirement graph):\n{graph_text}\n\n"
        f"The client's history here: {past or 'no failed checks recorded'}\n\n"
        "The standard's text:\n" + "\n\n".join(f"[PCI DSS page {s['page']}] {s['text'][:900]}" for s in standard) + "\n\n"
        "Remediation playbook:\n" + ("\n\n".join(p[:900] for p in playbook) or "(none)") + "\n\n"
        + (f"A reviewer found problems with the previous version of this finding: {task['feedback']}\n\n" if task["feedback"] else "")
        + "Fill in the Finding fields for this area (what went wrong, what good looks like, what to ask the "
        "client, sources). Every statement must come from the material above; list your sources.")
    finding = ask_structured(Finding, prompt)
    return {"findings": [{**finding.model_dump(), "requirement": number}]}


def reflect(state: BriefState) -> dict:
    latest = {}
    for f in state["findings"]:  # a re-researched area replaces its earlier finding
        latest[f["requirement"]] = f
    planned = [a["requirement"] for a in state["areas"]]
    review = ask_structured(Review, "Check this readiness brief like a senior assessor.\nPlanned areas: "
                                    f"{planned}\nFindings: {list(latest.values())}\n\nOk only if every planned area has a "
                                    "finding and every finding lists sources for what it claims. Otherwise list the "
                                    "requirement numbers to redo and say why.")
    return {"review": review.model_dump(), "reflections": state.get("reflections", 0) + 1}


def after_reflect(state: BriefState) -> list[Send] | str:
    if state["review"]["ok"] or state["reflections"] > MAX_REFLECTIONS or not state["review"]["redo"]:
        return "finalize"
    return dispatch(state)


def finalize(state: BriefState) -> dict:
    latest = {}
    for f in state.get("findings", []):
        latest[f["requirement"]] = f
    findings = [latest[a["requirement"]] for a in state.get("areas", []) if a["requirement"] in latest]
    if not state.get("history"):
        summary = f"No earlier reviews of {state['client']} with failed checks: nothing to focus on yet."
    else:
        summary = (f"{len(findings)} focus area(s) for {state['client']}, from {len(state['history'])} check(s) "
                   "that didn't pass in earlier reviews.")
    review = state.get("review") or {}
    return {"brief": {"client": state["client"], "summary": summary, "findings": findings,
                      "plan": state.get("areas", []), "reviewed_ok": review.get("ok"),
                      "review_notes": review.get("notes"), "reflections": state.get("reflections", 0)}}


def build_brief_graph(checkpointer=None):
    g = StateGraph(BriefState)
    g.add_node("plan", plan)
    g.add_node("research", research)
    g.add_node("reflect", reflect)
    g.add_node("finalize", finalize)
    g.add_edge(START, "plan")
    g.add_conditional_edges("plan", dispatch, ["research", "finalize"])
    g.add_edge("research", "reflect")
    g.add_conditional_edges("reflect", after_reflect, ["research", "finalize"])
    g.add_edge("finalize", END)
    return g.compile(checkpointer=checkpointer)


def readiness_brief(client: str, config: dict | None = None) -> dict:
    return build_brief_graph().invoke({"client": client, "findings": []}, config or {})["brief"]
