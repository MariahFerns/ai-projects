"""Agent 4 – Execute: commit generated tests, run them locally or on Jenkins, write the report."""

from __future__ import annotations

import json
from pathlib import Path

from agents.common import save_output, test_cases_to_markdown
from llm import get_llm, render_prompt, revision_block
from state import PipelineState
from tools import git_client, runner


def _results_for_prompt(execution: dict) -> str:
    slim = {k: v for k, v in execution.items() if k != "cases"}
    slim["cases"] = [{k: c[k] for k in ("name", "tc_id", "status", "time_s")} |
                     ({"message": c["message"][:800]} if c["status"] in ("failed", "error") else {})
                     for c in execution.get("cases", [])]
    return json.dumps(slim, indent=2)


def execution_agent(state: PipelineState) -> dict:
    key = state["jira_key"]
    feedback = state.get("feedback", "")

    # A rejected report only needs rewriting; re-run the tests only if there are no results yet
    # or the reviewer explicitly asked for it.
    execution = state.get("execution")
    if not execution or "rerun" in feedback.lower() or "re-run" in feedback.lower():
        branch = git_client.checkout_branch(key)
        paths = git_client.write_files(state["scripts"])  # picks up any edits made during script review
        sha = git_client.commit_and_push(key, paths, push=bool(state.get("push")))
        test_paths = [p for p in paths if Path(p).name.startswith("test_") or p.endswith("_test.py")]
        if state.get("run_mode") == "jenkins":
            if not state.get("push"):
                raise RuntimeError("Jenkins runs need the branch pushed; enable 'Push branch' and retry")
            execution = runner.run_jenkins(branch)
        else:
            execution = runner.run_local(key, test_paths)
        execution.update({"branch": branch, "commit": sha})
        save_output(key, "execution.json", json.dumps(execution, indent=2))

    prompt = render_prompt(
        "report",
        jira_key=key,
        summary=state.get("feature", {}).get("summary", ""),
        results=_results_for_prompt(execution),
        test_cases=test_cases_to_markdown(state.get("test_cases", [])),
        revision=revision_block(state.get("report", ""), feedback),
    )
    report = get_llm().invoke(prompt).content
    save_output(key, "report.md", report)
    return {"execution": execution, "report": report}
