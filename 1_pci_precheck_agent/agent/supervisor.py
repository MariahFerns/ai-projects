"""The assessor assistant: a supervisor graph that routes each request to ONE specialist.

    input_rail -> route -> review | standard | analytics | remediation | readiness | jira_ticket | out_of_scope
               -> output_rail -> answer

Why a supervisor instead of one agent with every tool: each specialist has a narrow job, its own prompt and
only the data it needs, so it can be tested and improved alone, and a request can't wander into tools it
has no business using. The route is decided by code (a trained classifier, the LLM only when unsure:
agent/router.py), not by a model choosing tools in a loop, so it's cheap, recorded and measurable.

The specialists reuse what the project already has:
    review        the review chat agent (agent/chat.py) on the selected review
    standard      GraphRAG (components/graph_rag.py: how requirements and prechecks connect) + the standard's text (RAG)
    analytics     guarded text-to-SQL (agent/analytics.py): a table and its explanation
    remediation   the remediation playbook (RAG)
    readiness     the client readiness brief: plan -> research -> reflect (agent/readiness_brief.py)
    jira_ticket   an ACTION: creates the Jira ticket for an approved fix. It pauses (interrupt) for a lead
                  assessor's approval first: the role-aware human-in-the-loop step
    out_of_scope  says what the assistant can help with

Rails on both sides (components/guardrails.py): a message that tries to give the assistant instructions is
refused before routing, and card numbers and other clients' names are removed from every answer.
The conversation is checkpointed in Postgres per user session, so every turn, route and approval is recorded.
"""

import re
from typing import Optional, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from agent import router
from components import guardrails

SPECIALISTS = list(router.INTENTS)


class AssistantState(TypedDict, total=False):
    question: str
    review_thread_id: Optional[str]  # the review the user has open, for the "review" specialist
    user: dict  # {"name", "role"} of who asked (set by the service from the verified token, never by the client)
    route: dict  # {"intent", "confidence", "router"}
    answer: str
    sources: list[str]
    table: Optional[dict]  # analytics: {"columns", "rows", "sql", "chart"}
    brief: Optional[dict]  # readiness: the brief
    refused: bool
    redactions: list[str]


def input_rail(state: AssistantState) -> Command:
    gate = guardrails.check_input(state["question"])
    if gate["allowed"]:
        return Command(goto="route")
    guardrails.log_event("input_refused", "refused", detail={"where": "assistant", "patterns": gate["patterns"],
                                                             "score": gate["score"]})
    return Command(goto=END, update={"answer": gate["reason"], "refused": True})


def route(state: AssistantState) -> Command:
    decision = router.route(state["question"])
    try:
        from components.metrics import ASSISTANT_ROUTES
        ASSISTANT_ROUTES.labels(decision["intent"], decision["router"]).inc()
    except ImportError:
        pass
    return Command(goto=decision["intent"], update={"route": decision})


def _llm(prompt: str) -> str:
    from agent.llm import ask_text
    return ask_text(prompt)


def review(state: AssistantState) -> dict:
    if not state.get("review_thread_id"):
        return {"answer": "This sounds like a question about one review: open the review first (choose it above), "
                          "then ask again."}
    from agent import chat
    reply = chat.ask(state["review_thread_id"], state["question"])
    return {"answer": reply["answer"], "sources": [f"{t['name']}({', '.join(f'{k}={v}' for k, v in t['args'].items())})"
                                                   for t in reply.get("tools", [])]}


def standard(state: AssistantState) -> dict:
    """GraphRAG + RAG: the graph says how things connect, the passages say what the standard's text says."""
    from components import graph_rag, vector_store

    numbers = graph_rag.requirements_in(state["question"])[:3]
    graph_text = "\n\n".join(graph_rag.requirement_context(n) for n in numbers)
    section = ".".join(numbers[0].split(".")[:2]) if numbers else None
    passages = vector_store.search_standard(state["question"], section, 4)
    sources = [f"PCI DSS {', '.join(p['requirements'][:3]) or 'general text'}, page {p['page']}" for p in passages]
    prompt = (
        "You answer questions about PCI DSS v4.0.1 for an assessor. Use ONLY the material below. Cite requirement "
        "numbers and pages in plain words, e.g. (PCI DSS 12.10.1, page 300). If the material doesn't answer it, say so.\n\n"
        + (f"How the requirements connect (requirement graph):\n{graph_text}\n\n" if graph_text else "")
        + "The standard's text:\n" + "\n\n".join(f"[{s}]\n{p['text'][:1200]}" for s, p in zip(sources, passages))
        + f"\n\nQuestion: {state['question']}")
    return {"answer": _llm(prompt), "sources": (["requirement graph: " + ", ".join(numbers)] if numbers else []) + sources}


def analytics(state: AssistantState) -> dict:
    from agent import analytics as text_to_sql
    # Whose rows: the asker's clients (row-level security, docker/analytics.sql). "clients" None = all (a lead),
    # missing = none: it fails closed
    asker = state.get("user") or {}
    clients = asker.get("clients", [])
    scope = None if clients is None or asker.get("role") == "lead_assessor" else frozenset(clients)
    try:
        result = text_to_sql.answer(state["question"], scope=scope)
    except Exception as exc:  # noqa: BLE001  (refused or failing SQL: say so)
        return {"answer": f"Couldn't answer that from the analytics views: {exc}"}
    return {"answer": result["explanation"], "table": {k: result[k] for k in ("columns", "rows", "sql", "chart")},
            "sources": ["analytics views (read-only SQL)"]}


def remediation(state: AssistantState) -> dict:
    from agent import lookups
    ids = re.findall(r"\b(?:GEN|ISP|IRP|SAT|PT|RA|NSC)-\d{2}\b", state["question"].upper())
    guidance = lookups.playbook_text(state["question"], 3, precheck_id=ids[0] if ids else None)
    prompt = ("You advise a PCI DSS assessor on how a client can fix a gap in their evidence. Use ONLY the remediation "
              "playbook entries below; keep it practical and short.\n\n"
              f"Playbook:\n{guidance}\n\nQuestion: {state['question']}")
    return {"answer": _llm(prompt), "sources": [f"remediation playbook{' (' + ids[0] + ')' if ids else ''}"]}


def readiness(state: AssistantState) -> dict:
    from agent.readiness_brief import readiness_brief
    clients = guardrails.known_organisations()
    question = state["question"].lower()
    client = next((c for c in sorted(clients, key=len, reverse=True)
                   if c.lower() in question or c.split()[0].lower() in question.split()), None)
    if not client:
        return {"answer": "Which client? Known clients: " + (", ".join(sorted(clients)) or "none yet") + "."}
    brief = readiness_brief(client)
    lines = [brief["summary"]] + [f"- **PCI DSS {f['requirement']}**: {f['what_went_wrong']} Ask for: {f['ask_the_client']}"
                                  for f in brief["findings"]]
    return {"answer": "\n".join(lines), "brief": brief,
            "sources": sorted({s for f in brief["findings"] for s in f["sources"]})}


def jira_ticket(state: AssistantState) -> dict:
    """An action that changes something outside the assistant: it waits for a lead assessor's approval."""
    from components import jira
    from storage import pg_records as records

    found = re.findall(r"\b\d+\b", state["question"])
    if not found:
        return {"answer": "Which thumbs-down analysis? Give its number, e.g. 'create the Jira ticket for analysis 3'."}
    analysis = records.get_thumbs_down_analysis(int(found[0]))
    if analysis is None:
        return {"answer": f"There's no thumbs-down analysis {found[0]}."}
    if analysis["status"] != "approved":
        return {"answer": f"Analysis {found[0]} is '{analysis['status']}': only approved fixes get a Jira ticket."}
    # Pause. The service resumes with the decision of a VERIFIED user ({"approve", "by": {"name", "role"}})
    decision = interrupt({"type": "approve_action", "action": "create_jira_ticket", "analysis_id": analysis["id"],
                          "summary": f"{analysis['precheck_id']}: {analysis['fix_type'].replace('_', ' ')}",
                          "needs_role": "lead_assessor"})
    if decision.get("by", {}).get("role") != "lead_assessor":
        return {"answer": "Not created: creating a Jira ticket needs a lead assessor's approval."}
    if not decision.get("approve"):
        return {"answer": f"Not created: {decision['by']['name']} rejected it."}
    ticket = jira.create_ticket_for_analysis(analysis["id"])
    if ticket["status"] == "dry_run":
        return {"answer": f"Approved by {decision['by']['name']}. Dry run (no Jira settings): would create "
                          f"\"{ticket['summary']}\"."}
    return {"answer": f"Approved by {decision['by']['name']}: {ticket['key']} {ticket['url']}", "sources": [ticket["url"]]}


def out_of_scope(state: AssistantState) -> dict:
    return {"answer": "I can help with: a review's documents and verdicts, what PCI DSS requires and how requirements "
                      "connect, counts and trends across reviews, how a client fixes a gap, a client readiness brief, "
                      "and creating the Jira ticket for an approved fix."}


def output_rail(state: AssistantState) -> dict:
    safe = guardrails.check_output(state.get("answer", ""), audience="internal")
    if safe["problems"]:
        guardrails.log_event("output_redacted", "redacted", detail={"where": "assistant", "problems": safe["problems"]})
    return {"answer": safe["text"], "redactions": safe["problems"]}


def build_supervisor(checkpointer=None):
    g = StateGraph(AssistantState)
    g.add_node("input_rail", input_rail, destinations=("route", END))
    g.add_node("route", route, destinations=tuple(SPECIALISTS))
    for name, fn in [("review", review), ("standard", standard), ("analytics", analytics), ("remediation", remediation),
                     ("readiness", readiness), ("jira_ticket", jira_ticket), ("out_of_scope", out_of_scope)]:
        g.add_node(name, fn)
        g.add_edge(name, "output_rail")
    g.add_node("output_rail", output_rail)
    g.add_edge(START, "input_rail")
    g.add_edge("output_rail", END)
    return g.compile(checkpointer=checkpointer)


# ---------- the service: used by the API and the app ----------

_graph = None


def _supervisor():
    global _graph
    if _graph is None:
        from storage.postgres_store import get_checkpointer
        _graph = build_supervisor(get_checkpointer())
    return _graph


def _config(user_name: str, session_id: str) -> dict:
    from components.tracing import run_config
    return run_config(f"assistant:{user_name}:{session_id}", source="assistant", run_name="assistant")


def _result(snapshot) -> dict:
    values = snapshot.values
    pending = [i.value for task in snapshot.tasks for i in task.interrupts]
    return {"answer": None if pending else values.get("answer"), "route": values.get("route"),
            "sources": values.get("sources", []), "table": values.get("table"), "brief": values.get("brief"),
            "refused": values.get("refused", False), "redactions": values.get("redactions", []),
            "pending_action": pending[0] if pending else None}


def ask(question: str, user, session_id: str, review_thread_id: str | None = None) -> dict:
    """One turn. Returns {"answer", "route", "sources", "table", "brief", "refused", "redactions", "pending_action"}."""
    graph = _supervisor()
    config = _config(user.name, session_id)
    if any(task.interrupts for task in graph.get_state(config).tasks):
        raise ValueError("An action is waiting for approval in this conversation: approve or reject it first")
    from components.auth import analytics_scope, scope_to_list
    asker = {"name": user.name, "role": user.role, "clients": scope_to_list(analytics_scope(user))}
    graph.invoke({"question": question, "review_thread_id": review_thread_id, "user": asker,
                  "route": None, "answer": None, "sources": [], "table": None, "brief": None, "refused": False,
                  "redactions": []}, config)
    return _result(graph.get_state(config))


def decide(user, session_id: str, approve: bool, owner: str | None = None) -> dict:
    """Approves or rejects the action the conversation waits at. owner: whose conversation (a lead may decide on
    an assessor's); the decider's role comes from their verified token, and the action itself re-checks it."""
    graph = _supervisor()
    config = _config(owner or user.name, session_id)
    graph.invoke(Command(resume={"approve": approve, "by": {"name": user.name, "role": user.role}}), config)
    return _result(graph.get_state(config))
