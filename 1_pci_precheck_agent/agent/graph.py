"""Wires the nodes together.

load_document -> classify_document -(unsure)-> confirm_doc_type -> classify_document   (loop, max 2)
              -> [load_prechecks || index_document || load_corrections || recall_client_history || map_tables]
                 (fan out)
              -> plan_checks (join; runs each check's table rule over every mapped table row)
              -> run_precheck x N (Send, map) -> verify_evidence (reduce)
              -> assessor_review (interrupt) -> save_feedback -> summarize -> remember_client
              -> request_report (interrupt) -> generate_report -> evaluate_report <-> revise_report   (loop, max 2)
              -> finalize_report

This file only connects nodes; what each node does is in nodes.py, memory.py and report.py.
Three kinds of edges are used:
    add_edge(a, b)                        always go from a to b
    add_conditional_edges(a, router, [])  a router function decides where to go next (the list names
                                          every possible destination, so LangGraph can draw the graph)
    add_edge([a, b, c], d)                JOIN: d runs once, after all of a, b, c have finished

Compared with one large prompt (or one agent with every tool), and why a graph:
    - Each node does one small job with its own prompt, so it can be tested, traced and improved alone.
    - The state is checkpointed after every step (PostgresSaver): a review can pause for a person
      (interrupt), survive a restart, and be resumed by any worker.
    - The control flow is code, not the model's choice: every precheck always runs, in parallel, and people
      approve at fixed points. An agent choosing its own path could skip a check.
"""

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.store.memory import InMemoryStore

from agent.memory import recall_client_history, remember_client
from agent.nodes import (
    PARALLEL,
    assessor_review,
    classify_document,
    confirm_doc_type,
    dispatch_checks,
    index_document,
    load_corrections,
    load_document,
    load_prechecks,
    map_tables,
    plan_checks,
    route_after_classify,
    route_after_load,
    route_after_summary,
    run_precheck,
    save_feedback,
    summarize,
    verify_evidence,
)
from agent.report import (
    evaluate_report,
    finalize_report,
    generate_report,
    request_report,
    revise_report,
    route_after_evaluate,
    route_after_request,
)
from agent.state import PrecheckState


def build_graph(checkpointer=None, store=None):
    """Builds and compiles the graph. The app and scripts pass the Postgres checkpointer and store;
    without them (e.g. a quick test) in-memory versions are used, which forget everything on exit."""
    # The graph's state has the shape of PrecheckState (agent/state.py)
    builder = StateGraph(PrecheckState)

    # Register every node under a name; edges and routers refer to these names
    for name, fn in [
        ("load_document", load_document), ("classify_document", classify_document),
        ("confirm_doc_type", confirm_doc_type), ("load_prechecks", load_prechecks),
        ("index_document", index_document), ("load_corrections", load_corrections),
        ("recall_client_history", recall_client_history), ("map_tables", map_tables),
        ("plan_checks", plan_checks), ("run_precheck", run_precheck), ("verify_evidence", verify_evidence),
        ("assessor_review", assessor_review), ("save_feedback", save_feedback), ("summarize", summarize),
        ("remember_client", remember_client), ("request_report", request_report),
        ("generate_report", generate_report), ("evaluate_report", evaluate_report),
        ("revise_report", revise_report), ("finalize_report", finalize_report),
    ]:
        builder.add_node(name, fn)

    builder.add_edge(START, "load_document")  # START: where every run begins
    # Text found -> classify; nothing readable (blank/scanned without text) -> straight to the summary
    builder.add_conditional_edges("load_document", route_after_load, ["classify_document", "summarize"])

    # Sure of the type: fan out. Unsure: ask the uploader and classify again (loop).
    builder.add_conditional_edges("classify_document", route_after_classify,
                                  [*PARALLEL, "confirm_doc_type", "summarize"])
    builder.add_edge("confirm_doc_type", "classify_document")  # an edge BACK = the loop

    # Join, then map: one run_precheck per check, all in parallel
    builder.add_edge(PARALLEL, "plan_checks")  # join: plan_checks waits for all the parallel nodes
    # dispatch_checks returns Send objects (one per check) instead of a node name: the map step
    builder.add_conditional_edges("plan_checks", dispatch_checks, ["run_precheck"])

    # Reduce: verify_evidence runs once, after every run_precheck has finished
    # (all the Send tasks belong to the same step, so LangGraph waits for every one of them)
    builder.add_edge("run_precheck", "verify_evidence")
    builder.add_edge("verify_evidence", "assessor_review")
    builder.add_edge("assessor_review", "save_feedback")
    builder.add_edge("save_feedback", "summarize")

    # Remember this client's results, then offer a client report
    builder.add_conditional_edges("summarize", route_after_summary, ["remember_client", END])
    builder.add_edge("remember_client", "request_report")
    builder.add_conditional_edges("request_report", route_after_request, ["generate_report", END])

    # Quality loop: generate -> evaluate -(problems)-> revise -> evaluate ... -> finalize
    builder.add_edge("generate_report", "evaluate_report")
    builder.add_conditional_edges("evaluate_report", route_after_evaluate, ["revise_report", "finalize_report"])
    builder.add_edge("revise_report", "evaluate_report")
    builder.add_edge("finalize_report", END)

    # interrupt() needs a checkpointer and the memory nodes need a store.
    # The app and scripts pass the Postgres ones (storage/postgres_store.py).
    # checkpointer: saves the state after every step, per thread_id (pause/resume, restarts)
    # store:        long-term memory shared by all threads (client history), injected into nodes that
    #               declare a `store` parameter
    # compile() checks the wiring (e.g. edges to unknown nodes) and returns a runnable graph
    # with .invoke(), .get_state(), .update_state(), ...
    return builder.compile(checkpointer=checkpointer or InMemorySaver(), store=store or InMemoryStore())
