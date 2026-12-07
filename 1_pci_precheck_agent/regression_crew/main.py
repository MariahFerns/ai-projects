r"""Runs the regression investigation crew, and grades it on seeded cases.

    (own venv, see README "Regression investigation crew")
    regression_crew\.venv\Scripts\python regression_crew\main.py --version 1.1.0        a real case (+ MCP tools)
    regression_crew\.venv\Scripts\python regression_crew\main.py --scenario chunk_size  a seeded case, graded
    regression_crew\.venv\Scripts\python regression_crew\main.py --scenario all         all seeded cases

A real case is reports/release/<version>/regression_case.json from scripts/collect_release_evidence.py.
Writes investigation.json and investigation.md next to it (scenarios: reports/release/investigations/).
Grading (scenarios only: their planted causes are known, and hidden from the crew):
    cause      each regressed check's cause must match the planted one
    culprit    and so must the file blamed for it (null where nothing in the diff caused it)
The investigation never changes a release verdict: that's the gate's job (release/readiness.py).
"""

import argparse
import json
import sys
import time
from pathlib import Path

from crew import PROJECT, RegressionReport, build_crew, pci_mcp_params, report_markdown

RELEASES = PROJECT / "reports" / "release"
SCENARIOS = Path(__file__).resolve().parent / "scenarios"


def grade(report: RegressionReport, expected: list[dict]) -> dict:
    got = {(c.sample, c.precheck_id): c for c in report.checks}
    rows = []
    for e in expected:
        c = got.get((e["sample"], e["precheck_id"]))
        rows.append({"check": f"{e['sample']} / {e['precheck_id']}", "expected_cause": e["cause"],
                     "got_cause": c.cause if c else None, "cause_ok": bool(c and c.cause == e["cause"]),
                     "expected_culprit": e["culprit_file"], "got_culprit": c.culprit_file if c else None,
                     "culprit_ok": bool(c and (c.culprit_file or None) == e["culprit_file"])})
    return {"checks": rows, "causes": sum(r["cause_ok"] for r in rows), "culprits": sum(r["culprit_ok"] for r in rows),
            "total": len(rows)}


def investigate(case: dict, out_dir: Path, use_mcp: bool, verbose: bool, expected: list[dict] | None = None) -> dict:
    if not case["regressions"]:
        print(f"Nothing to investigate: no check flipped from right to wrong against {case['baseline']}.")
        return {}
    started = time.time()
    adapter = None
    tools = []
    if use_mcp and (params := pci_mcp_params()):
        from crewai_tools import MCPServerAdapter
        try:
            adapter = MCPServerAdapter(params, "find_text_in_review_documents", "search_review_documents",
                                       "search_pci_standard", connect_timeout=60)
            tools = list(adapter.tools)
        except Exception as e:  # noqa: BLE001  (fall back to what the case file holds)
            print(f"  [MCP server unavailable: {type(e).__name__}: {str(e)[:120]}]")
    print(f"  [MCP tools: {', '.join(t.name for t in tools) or 'none (local stand-ins)'}]")
    try:
        for attempt in (1, 2):
            try:
                result = build_crew(case, tools, verbose).kickoff()
                break
            except Exception as e:  # noqa: BLE001
                # Groq rejects a malformed tool call outright ("tool_use_failed") and CrewAI doesn't retry it:
                # run the crew once more, as agent/llm.py does for single calls
                if attempt == 2 or "tool_use_failed" not in str(e):
                    raise
                print("  [a tool call was rejected (tool_use_failed): running the crew again]")
    finally:
        if adapter:
            adapter.stop()

    report = RegressionReport.model_validate_json(result.tasks_output[-1].raw)  # passed the guardrail
    usage = result.token_usage.model_dump() if getattr(result, "token_usage", None) else {}
    record = {"case": {k: case[k] for k in ("current", "baseline", "compared")}, "report": report.model_dump(),
              "analyst_reports": {o.agent: o.raw for o in result.tasks_output[:-1]},
              "token_usage": usage, "seconds": round(time.time() - started)}
    if expected is not None:
        record["grade"] = grade(report, expected)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "investigation.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    (out_dir / "investigation.md").write_text(report_markdown(report, case), encoding="utf-8")

    print(f"\n=== {case['current']} vs {case['baseline']} ===\n{report.summary}")
    for c in report.checks:
        print(f"  {c.sample} / {c.precheck_id}: {c.cause} (culprit {c.culprit_file or '-'})")
    print(f"Overall: {report.overall_cause} [{report.confidence}]")
    if expected is not None:
        g = record["grade"]
        for r in g["checks"]:
            if not (r["cause_ok"] and r["culprit_ok"]):
                print(f"  ✗ {r['check']}: expected {r['expected_cause']} / {r['expected_culprit']}, "
                      f"got {r['got_cause']} / {r['got_culprit']}")
        print(f"GRADE: causes {g['causes']}/{g['total']}, culprits {g['culprits']}/{g['total']}"
              f" | tokens {usage.get('total_tokens', '?')}, {record['seconds']} s")
    else:
        print(f"tokens {usage.get('total_tokens', '?')}, {record['seconds']} s")
    print(f"Saved: {out_dir / 'investigation.md'}")
    return record


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Regression investigation crew (CrewAI)")
    which = parser.add_mutually_exclusive_group(required=True)
    which.add_argument("--version", help="investigate reports/release/<version>/regression_case.json")
    which.add_argument("--scenario", help="a seeded case from regression_crew/scenarios, or 'all'")
    parser.add_argument("--no-mcp", action="store_true", help="real case without MCP tools")
    parser.add_argument("--verbose", action="store_true", help="show every agent step")
    args = parser.parse_args()

    if args.version:
        path = RELEASES / args.version / "regression_case.json"
        if not path.exists():
            sys.exit(f"No case for {args.version}: run scripts\\collect_release_evidence.py --version {args.version}")
        investigate(json.loads(path.read_text(encoding="utf-8")), path.parent, not args.no_mcp, args.verbose)
        return
    names = sorted(p.stem for p in SCENARIOS.glob("*.json")) if args.scenario == "all" else [args.scenario]
    results = []
    for name in names:
        case = json.loads((SCENARIOS / f"{name}.json").read_text(encoding="utf-8"))
        expected = case.pop("expected")  # the planted causes stay hidden from the crew
        case.pop("about", None)
        # Scenarios run without MCP: the live server would answer from the real database, not the scenario
        results.append(investigate(case, RELEASES / "investigations" / name, use_mcp=False,
                                   verbose=args.verbose, expected=expected))
    if len(results) > 1:
        total = sum(r["grade"]["total"] for r in results)
        print(f"\nAll cases: causes {sum(r['grade']['causes'] for r in results)}/{total}, "
              f"culprits {sum(r['grade']['culprits'] for r in results)}/{total} "
              f"(tokens {sum(r['token_usage'].get('total_tokens', 0) for r in results)})")


if __name__ == "__main__":
    main()
