"""Pure checks used by eval/run_eval.py: no LLM, no files written, no environment changes (unit-tested)."""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

STORIES = {  # story -> the planted bug that its tests should catch
    "DEMO-1": "stack_coupons",
    "LOGIN-2": "no_reset_on_success",
    "SHIP-3": "free_shipping_boundary",
    "CANCEL-4": "shipped_cancellable",
}


def ac_count(acceptance_criteria: str) -> int:
    """Number of numbered criteria ('1. ...', '2. ...') in a story's acceptance criteria."""
    return len(re.findall(r"(?m)^\s*\d+\.\s", acceptance_criteria))


def ac_ids_in(text: str) -> set[int]:
    """AC numbers mentioned as AC-1, AC 2, AC3 (also 'AC-1, AC-3' and ranges like 'AC-1 to AC-3' / 'AC-1-3')."""
    found: set[int] = set()
    # Models often write a non-breaking hyphen (U+2011) or another dash: AC‑1
    sep = r"[\s\-\u2010-\u2015]"
    for a, b in re.findall(rf"\bAC{sep}?(\d+)(?:\s*(?:{sep}|to)\s*(?:AC{sep}?)?(\d+))?", text, flags=re.I):
        lo, hi = int(a), int(b or a)
        found.update(range(lo, hi + 1) if hi >= lo and hi - lo < 20 else [lo])
    return found


def case_mix(cases: list[dict]) -> dict:
    types = [c.get("type", "") for c in cases]
    return {t: types.count(t) for t in ("positive", "negative", "edge")}


def count_tests(junit_xml: Path) -> dict:
    """Totals from a pytest JUnit report."""
    if not junit_xml.exists():
        return {"tests": 0, "passed": 0, "failed": 0, "errors": 0, "skipped": 0}
    root = ET.parse(junit_xml).getroot()
    suites = [root] if root.tag == "testsuite" else list(root)
    t = {k: sum(int(s.get(k, 0)) for s in suites) for k in ("tests", "failures", "errors", "skipped")}
    passed = t["tests"] - t["failures"] - t["errors"] - t["skipped"]
    return {"tests": t["tests"], "passed": passed, "failed": t["failures"], "errors": t["errors"], "skipped": t["skipped"]}


def parse_judge(text: str, n: int) -> dict[int, bool]:
    """The judge answers {"AC-1": {"covered": true, ...}, ...}; missing criteria count as not covered."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.S)
    data = json.loads(m.group(1) if m else text[text.find("{"): text.rfind("}") + 1])
    out = {}
    for i in range(1, n + 1):
        v = data.get(f"AC-{i}") or data.get(f"AC{i}") or data.get(str(i)) or {}
        out[i] = bool(v.get("covered")) if isinstance(v, dict) else bool(v)
    return out
