"""Agent 2 – Test case creation: approved spike + dev code + architecture docs -> structured test cases."""

from __future__ import annotations

import json

from agents.common import save_output, sources_summary, test_cases_to_markdown
from llm import get_llm, render_prompt, revision_block
from rag.retriever import format_context, retrieve
from state import PipelineState, TestCaseList


def testcase_agent(state: PipelineState) -> dict:
    key = state["jira_key"]
    spike = state["spike"]

    query = f"{state.get('feature', {}).get('summary', '')}\n{spike[:1500]}"
    code_hits = retrieve("dev_code", query)
    arch_hits = retrieve("architecture", query)

    previous = json.dumps(state.get("test_cases", []), indent=2) if state.get("test_cases") else ""
    prompt = render_prompt(
        "testcases",
        spike=spike,
        code_context=format_context(code_hits),
        architecture_context=format_context(arch_hits),
        revision=revision_block(previous, state.get("feedback", "")),
    )
    result: TestCaseList = get_llm().with_structured_output(TestCaseList).invoke(prompt)
    cases = [c.model_dump() for c in result.test_cases]

    save_output(key, "testcases.json", json.dumps(cases, indent=2))
    save_output(key, "testcases.md", test_cases_to_markdown(cases))
    return {
        "test_cases": cases,
        "sources": {**state.get("sources", {}), "test_cases": sources_summary(code_hits + arch_hits)},
    }
