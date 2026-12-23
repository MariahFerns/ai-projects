"""Pure checks used by eval/run_eval.py: no LLM, browser or network (unit-tested in tests/test_eval.py)."""
from __future__ import annotations

import re

# Public pages made for practising test automation
SITES = {
    "the-internet-login": "https://the-internet.herokuapp.com/login",
    "saucedemo": "https://www.saucedemo.com/",
    "todomvc": "https://demo.playwright.dev/todomvc/",
    "practice-login": "https://practicetestautomation.com/practice-test-login/",
}


def code_blocks(markdown: str) -> list[str]:
    """TypeScript/JavaScript code blocks from the model's answer; the whole answer if it has no fences."""
    blocks = re.findall(r"```(?:typescript|ts|javascript|js)?[^\n]*\n(.*?)```", markdown, flags=re.S | re.I)
    if not blocks and "test(" in markdown:
        blocks = [markdown]
    return [b.strip() + "\n" for b in blocks if "test(" in b or "test.describe(" in b]


def count_test_cases(text: str) -> int:
    """Distinct test cases: ids like TC-001 / TC_01 / Test Case 3, or else numbered headings, table rows, or
    numbered lines. Headings come before numbered lines, so the numbered steps inside each case aren't counted."""
    ids = {int(n) for n in re.findall(r"\b(?:TC|Test\s*Case)[\s#:_-]*0*(\d{1,3})\b", text, flags=re.I)}
    if ids:
        return len(ids)
    headings = re.findall(r"(?m)^\s*#+\s*(?:\*\*)?\s*\d{1,3}[.):]", text)  # "### **1. Negative test case: ..."
    if headings:
        return len(headings)
    rows = re.findall(r"(?m)^\|\s*\d+\s*\|", text)
    return len(rows) or len(re.findall(r"(?m)^\s*(?:#+\s*|\*\*)?\d{1,2}[.)]\s", text))


def mentions_case_kind(text: str, kind: str) -> bool:
    """Whether the test cases include a negative / edge case, as labelled by the model."""
    pattern = {"negative": r"\bnegative\b", "edge": r"\bedge\b|\bboundary\b"}[kind]
    return re.search(pattern, text, flags=re.I) is not None


def playwright_summary(report: dict) -> dict:
    """Counts from Playwright's JSON reporter. Files that fail to load show up in report['errors']."""
    stats = report.get("stats", {})
    errors = [e.get("message", "")[:300] for e in report.get("errors", [])]
    tests = stats.get("expected", 0) + stats.get("unexpected", 0) + stats.get("flaky", 0) + stats.get("skipped", 0)
    return {
        "loaded": tests > 0 and not errors,
        "tests": tests,
        "passed": stats.get("expected", 0) + stats.get("flaky", 0),
        "failed": stats.get("unexpected", 0),
        "skipped": stats.get("skipped", 0),
        "load_errors": errors,
    }
