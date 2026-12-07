"""Shared pipeline state and the structured outputs each agent produces."""

from __future__ import annotations

from typing import Literal, TypedDict

from pydantic import BaseModel, Field


class TestCase(BaseModel):
    id: str = Field(description="Unique id, e.g. TC-001")
    title: str
    priority: Literal["P1", "P2", "P3"] = "P2"
    type: Literal["positive", "negative", "edge"] = "positive"
    preconditions: str = Field(default="", description="Newline-separated preconditions")
    steps: str = Field(description="Numbered, newline-separated steps")
    expected: str = Field(description="Expected result")
    traceability: str = Field(default="", description="Acceptance criterion / requirement this covers")


class TestCaseList(BaseModel):
    test_cases: list[TestCase]


class ScriptFile(BaseModel):
    path: str = Field(description="Path relative to the automation repo root, e.g. tests/checkout/test_coupon.py")
    content: str = Field(description="Full file content")


class ScriptBundle(BaseModel):
    files: list[ScriptFile]
    notes: str = Field(default="", description="Assumptions, new fixtures/page objects needed, TODOs for the reviewer")


class PipelineState(TypedDict, total=False):
    # Inputs (set by the UI when a run starts)
    jira_key: str
    feature: dict           # pre-filled to skip the JIRA fetch (offline / pasted feature)
    run_mode: str           # "local" | "jenkins"
    push: bool              # push the generated branch to origin
    post_to_jira: bool      # post the final report as a JIRA comment

    # Agent outputs
    spike: str                  # Agent 1, markdown
    test_cases: list[dict]      # Agent 2, TestCase dicts
    scripts: list[dict]         # Agent 3, ScriptFile dicts
    script_notes: str
    validation: str             # py_compile + pytest --collect-only output
    execution: dict             # Agent 4, parsed results
    report: str                 # Agent 4, markdown

    # HIL bookkeeping
    feedback: str               # reviewer feedback for the stage being redone
    attempts: dict              # stage -> number of rejections
    sources: dict               # stage -> retrieved RAG sources (shown to the reviewer)
