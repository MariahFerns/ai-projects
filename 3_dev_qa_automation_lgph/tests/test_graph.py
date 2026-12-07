"""Graph routing tests with fake agents: no LLM, RAG or JIRA needed."""

from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from graph import build_graph, pending_review, thread_config

CFG = thread_config("T-1")


def fake_agents(calls: list):
    def spike(state):
        calls.append(("spike", state.get("feedback", "")))
        return {"spike": f"spike v{sum(c[0] == 'spike' for c in calls)}"}

    def testcases(state):
        calls.append(("test_cases", state.get("feedback", "")))
        return {"test_cases": [{"id": "TC-001", "title": "t", "steps": "1. do", "expected": "ok"}]}

    def automation(state):
        calls.append(("scripts", state.get("feedback", "")))
        return {"scripts": [{"path": "tests/test_x.py", "content": "def test_x(): pass"}],
                "script_notes": "", "validation": "PASSED"}

    def execution(state):
        calls.append(("report", state.get("feedback", "")))
        return {"execution": {"total": 1, "passed": 1}, "report": "all good"}

    return {"spike_agent": spike, "testcase_agent": testcases,
            "automation_agent": automation, "execution_agent": execution}


def make(calls, max_retries=3):
    return build_graph(agents=fake_agents(calls), checkpointer=MemorySaver(), max_retries=max_retries)


def approve(graph):
    graph.invoke(Command(resume={"action": "approve"}), CFG)


def test_approve_every_stage_runs_all_agents_in_order():
    calls = []
    graph = make(calls)
    graph.invoke({"jira_key": "T-1"}, CFG)
    stages = []
    while (payload := pending_review(graph, "T-1")) is not None:
        stages.append(payload["stage"])
        approve(graph)
    assert stages == ["spike", "test_cases", "scripts", "report"]
    assert [c[0] for c in calls] == stages
    assert graph.get_state(CFG).values["report"] == "all good"


def test_reject_reruns_same_agent_with_feedback_then_clears_it():
    calls = []
    graph = make(calls)
    graph.invoke({"jira_key": "T-1"}, CFG)
    graph.invoke(Command(resume={"action": "reject", "feedback": "add risks"}), CFG)

    payload = pending_review(graph, "T-1")
    assert payload["stage"] == "spike"
    assert payload["content"] == "spike v2"
    assert payload["attempt"] == 2
    assert calls == [("spike", ""), ("spike", "add risks")]

    approve(graph)
    assert calls[-1] == ("test_cases", "")  # feedback does not leak into the next agent


def test_edit_replaces_agent_output():
    calls = []
    graph = make(calls)
    graph.invoke({"jira_key": "T-1"}, CFG)
    graph.invoke(Command(resume={"action": "edit", "content": "human spike"}), CFG)
    assert graph.get_state(CFG).values["spike"] == "human spike"
    assert pending_review(graph, "T-1")["stage"] == "test_cases"


def test_reject_after_retry_limit_asks_reviewer_again_without_rerunning():
    calls = []
    graph = make(calls, max_retries=1)
    graph.invoke({"jira_key": "T-1"}, CFG)
    graph.invoke(Command(resume={"action": "reject", "feedback": "x"}), CFG)
    assert pending_review(graph, "T-1")["retries_left"] == 0
    graph.invoke(Command(resume={"action": "reject", "feedback": "y"}), CFG)
    assert len(calls) == 2
    assert pending_review(graph, "T-1")["stage"] == "spike"
