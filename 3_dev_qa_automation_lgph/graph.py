"""LangGraph pipeline: 4 agents, each followed by a human review (interrupt) node.

    spike -> review -> test_cases -> review -> scripts -> review -> execute -> review -> finalize

The UI resumes a paused review with Command(resume={"action": "approve" | "edit" | "reject",
"content": <edited output, for edit>, "feedback": <text, for reject>}).
"""

from __future__ import annotations

import sqlite3
from typing import Callable

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

import config
from state import PipelineState

# stage name -> (agent node, state key the reviewer approves/edits, extra state keys shown for context)
STAGES = {
    "spike": ("spike_agent", "spike", []),
    "test_cases": ("testcase_agent", "test_cases", []),
    "scripts": ("automation_agent", "scripts", ["script_notes", "validation"]),
    "report": ("execution_agent", "report", ["execution"]),
}
STAGE_ORDER = list(STAGES)


def _default_agents() -> dict[str, Callable]:
    from agents.automation_agent import automation_agent
    from agents.execution_agent import execution_agent
    from agents.spike_agent import spike_agent
    from agents.testcase_agent import testcase_agent

    return {"spike_agent": spike_agent, "testcase_agent": testcase_agent,
            "automation_agent": automation_agent, "execution_agent": execution_agent}


def make_review(stage: str, next_node: str, max_retries: int):
    agent_node, key, extras = STAGES[stage]

    def review(state: PipelineState) -> Command:
        attempts = dict(state.get("attempts", {}))
        retries_left = max(0, max_retries - attempts.get(stage, 0))
        decision = interrupt({
            "stage": stage,
            "content": state.get(key),
            "extra": {k: state.get(k) for k in extras},
            "sources": state.get("sources", {}).get(stage, []),
            "attempt": attempts.get(stage, 0) + 1,
            "retries_left": retries_left,
        })
        action = decision.get("action")

        if action == "reject":
            if retries_left == 0:
                # Out of automatic retries: ask the reviewer again (they must edit or approve).
                return Command(goto=f"review_{stage}")
            attempts[stage] = attempts.get(stage, 0) + 1
            return Command(goto=agent_node, update={"feedback": decision.get("feedback", ""), "attempts": attempts})

        update: dict = {"feedback": ""}
        if action == "edit":
            update[key] = decision["content"]
        elif action != "approve":
            raise ValueError(f"Unknown review action: {action!r}")
        return Command(goto=next_node, update=update)

    review.__name__ = f"review_{stage}"
    return review


def finalize(state: PipelineState) -> dict:
    if state.get("post_to_jira"):
        from tools.jira_client import add_comment

        add_comment(state["jira_key"], f"QA agent pipeline report\n\n{state.get('report', '')}")
    return {}


def build_graph(agents: dict[str, Callable] | None = None, checkpointer=None, max_retries: int | None = None):
    agents = agents or _default_agents()
    max_retries = config.MAX_RETRIES if max_retries is None else max_retries

    g = StateGraph(PipelineState)
    for i, stage in enumerate(STAGE_ORDER):
        agent_node = STAGES[stage][0]
        next_node = STAGES[STAGE_ORDER[i + 1]][0] if i + 1 < len(STAGE_ORDER) else "finalize"
        g.add_node(agent_node, agents[agent_node])
        g.add_node(f"review_{stage}", make_review(stage, next_node, max_retries),
                   destinations=(agent_node, next_node, f"review_{stage}"))
        g.add_edge(agent_node, f"review_{stage}")
    g.add_node("finalize", finalize)
    g.add_edge(START, STAGES[STAGE_ORDER[0]][0])
    g.add_edge("finalize", END)

    if checkpointer is None:
        from langgraph.checkpoint.sqlite import SqliteSaver

        config.CHECKPOINT_DB.parent.mkdir(parents=True, exist_ok=True)
        checkpointer = SqliteSaver(sqlite3.connect(config.CHECKPOINT_DB, check_same_thread=False))
    return g.compile(checkpointer=checkpointer)


def thread_config(jira_key: str) -> dict:
    return {"configurable": {"thread_id": jira_key}}


def pending_review(graph, jira_key: str) -> dict | None:
    """The interrupt payload the run is waiting on, or None if it is not paused at a review."""
    snapshot = graph.get_state(thread_config(jira_key))
    for task in snapshot.tasks:
        for intr in task.interrupts:
            return intr.value
    return None
