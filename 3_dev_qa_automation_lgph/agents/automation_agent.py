"""Agent 3 – Automation scripts: approved test cases + automation repo conventions -> pytest/Playwright files."""

from __future__ import annotations

import config
from agents.common import save_output, sources_summary, test_cases_to_markdown
from ingestion.code_loader import repo_tree
from llm import get_llm, render_prompt, revision_block
from rag.retriever import format_context, retrieve
from state import PipelineState, ScriptBundle
from tools import git_client, runner

FRAMEWORK_FILES = ["conftest.py", "pytest.ini", "pyproject.toml", "setup.cfg", "tox.ini"]
MAX_FRAMEWORK_CHARS = 6000


def _framework_files(repo) -> str:
    """Root + tests-dir conftest and pytest config, read directly: these define how every test must be written."""
    parts = []
    for rel in FRAMEWORK_FILES + [f"{config.AUTOMATION_TESTS_DIR}/conftest.py"]:
        path = repo / rel
        if path.is_file():
            text = path.read_text(encoding="utf-8", errors="ignore")
            if rel == "pyproject.toml" and "[tool.pytest" not in text:
                continue
            parts.append(f"### {rel}\n```\n{text[:MAX_FRAMEWORK_CHARS]}\n```")
    return "\n\n".join(parts) or "(no conftest.py / pytest config found at the repo root)"


def _marker(jira_key: str) -> str:
    return "qa_" + "".join(ch if ch.isalnum() else "_" for ch in jira_key.lower())


def automation_agent(state: PipelineState) -> dict:
    key = state["jira_key"]
    cases = state["test_cases"]
    repo = git_client.ensure_automation_repo()
    git_client.checkout_branch(key)

    hits = retrieve("automation_repo", "conftest fixtures page object base page login setup", k=4)
    for case in cases[:8]:  # a few targeted lookups for similar existing tests / page objects
        hits += retrieve("automation_repo", f"{case['title']}\n{case['steps'][:300]}", k=2)
    seen, unique_hits = set(), []
    for h in hits:
        if (h["source"], h["text"][:80]) not in seen:
            seen.add((h["source"], h["text"][:80]))
            unique_hits.append(h)

    previous = "\n\n".join(f"--- {f['path']}\n{f['content']}" for f in state.get("scripts", []))
    prompt = render_prompt(
        "automation",
        jira_key=key,
        summary=state.get("feature", {}).get("summary", ""),
        test_cases=test_cases_to_markdown(cases),
        repo_tree=repo_tree(repo),
        framework_files=_framework_files(repo),
        automation_context=format_context(unique_hits[:12]),
        tests_dir=config.AUTOMATION_TESTS_DIR,
        marker=_marker(key),
        revision=revision_block(previous, state.get("feedback", "")),
    )
    bundle: ScriptBundle = get_llm().with_structured_output(ScriptBundle).invoke(prompt)
    files = [f.model_dump() for f in bundle.files]

    paths = git_client.write_files(files, previous=state.get("scripts"))
    ok, validation = runner.validate(paths)
    validation = ("PASSED" if ok else "FAILED") + "\n\n" + validation
    for f in files:
        save_output(key, "scripts/" + f["path"].replace("/", "__"), f["content"])
    return {
        "scripts": files,
        "script_notes": bundle.notes,
        "validation": validation,
        "sources": {**state.get("sources", {}), "scripts": sources_summary(unique_hits[:12])},
    }
