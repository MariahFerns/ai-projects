r"""Tests the regression case builder (release/regression.py): no LLM, no database, instant.

    .venv\Scripts\python scripts\test_regression_case.py

build_case must find exactly the checks that flipped (both ways), only on samples both runs evaluated, with
the expected evidence phrase attached; code_diffs must diff two snapshots and say when one is missing.
"""

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from release.regression import build_case, code_diffs  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def run(checks: dict, totals: float) -> dict:
    """A run_samples-style detail: {sample: {pid: (expected, got, retrieval_hit)}}."""
    return {"run_at": "2026-11-27T10:00:00", "totals": {"verdict_agreement": totals},
            "samples": {s: {"thread_id": f"t-{s}", "checks": {
                pid: {"expected": e, "got": g, "verdict_ok": e == g, "retrieval_hit": h, "reason": f"{pid} reason"}
                for pid, (e, g, h) in c.items()}} for s, c in checks.items()}}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    before = run({"a.pdf": {"X-1": ("pass", "pass", True), "X-2": ("fail", "pass", True), "X-3": ("pass", "pass", True),
                            "X-4": ("pass", "fail", False)},
                  "old.pdf": {"Y-1": ("pass", "pass", True)}}, 0.6)
    after = run({"a.pdf": {"X-1": ("pass", "insufficient", False), "X-2": ("fail", "fail", True),
                           "X-3": ("pass", "pass", True), "X-4": ("pass", "fail", True)},
                 "new.pdf": {"Z-1": ("pass", "fail", True)}}, 0.5)
    expected = {"a.pdf": {"checks": {"X-1": {"verdict": "pass", "evidence_contains": "approved by the CFO"}}}}
    passages = {("a.pdf", "X-1"): [{"rank": 1, "location": "a.pdf, page 1", "text": "x" * 2000}]}
    case = build_case(after, before, expected, current_label="now", baseline_label="before", retrieved_now=passages)

    regs = {(r["sample"], r["precheck_id"]) for r in case["regressions"]}
    check("finds the regression (right before, wrong now)", regs == {("a.pdf", "X-1")}, str(regs))
    check("finds the fix (wrong before, right now)",
          [(f["sample"], f["precheck_id"]) for f in case["fixes"]] == [("a.pdf", "X-2")])
    check("a check wrong both times is 'still wrong', not a regression",
          case["still_wrong"] == [{"sample": "a.pdf", "precheck_id": "X-4"}])
    check("compares only samples both runs evaluated",
          case["compared"]["shared_checks"] == 4 and case["compared"]["samples_only_in_current"] == ["new.pdf"])
    r = case["regressions"][0]
    check("attaches the evidence phrase and both verdicts",
          r["evidence_should_contain"] == "approved by the CFO" and (r["got_before"], r["got_now"]) == ("pass", "insufficient")
          and r["retrieval_hit_before"] is True and r["retrieval_hit_now"] is False)
    check("passages are trimmed", len(r["retrieved_now"][0]["text"]) == 600 and r["retrieved_before"] == [])

    with tempfile.TemporaryDirectory() as tmp:
        old, new = Path(tmp, "old"), Path(tmp, "new")
        for base, top_k in ((old, 3), (new, 1)):
            (base / "agent").mkdir(parents=True)
            (base / "config.py").write_text(f"MAX_CHUNK_TOKENS = 256\nDOC_TOP_K = {top_k}\n", encoding="utf-8")
            (base / "agent" / "nodes.py").write_text("PROMPT = 'judge'\n", encoding="utf-8")
        diffs = code_diffs(new, old)
        check("diffs only the changed file", list(diffs) == ["config.py"], str(list(diffs)))
        check("the diff shows the change", "-DOC_TOP_K = 3" in diffs["config.py"] and "+DOC_TOP_K = 1" in diffs["config.py"])
        missing = code_diffs(new, None)
        check("no baseline snapshot: says so", list(missing) == ["_note"] and "not available" in missing["_note"])

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
