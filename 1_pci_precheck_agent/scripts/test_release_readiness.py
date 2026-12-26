r"""Tests the release answer key (release/readiness.py): no LLM, no database, instant.

    .venv\Scripts\python scripts\test_release_readiness.py

Each seeded scenario (release/scenarios/*.json) must give its expected verdict, failing gates and
warnings, and the thresholds must behave at their edges (exactly 2 points down still passes).
"""

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from release.readiness import evaluate  # noqa: E402

SCENARIOS = ROOT / "release" / "scenarios"  # evidence fixtures with planted problems
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def status(result: dict, gate_id: str) -> str:
    return next(g["status"] for g in result["gates"] if g["id"] == gate_id)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    clean = None
    for path in sorted(SCENARIOS.glob("*.json")):
        s = json.loads(path.read_text(encoding="utf-8"))
        r, exp = evaluate(s), s["scenario"]
        check(f"{path.stem}: {exp['expected_verdict']}, failing {exp['expected_failing'] or 'none'}",
              r["verdict"] == exp["expected_verdict"] and r["failing"] == exp["expected_failing"]
              and r["warnings"] == exp["expected_warnings"],
              f"got {r['verdict']}, failing {r['failing']}, warnings {r['warnings']}")
        if path.stem == "clean_go":
            clean = s

    # Threshold edges, on the clean scenario (baseline 88.89% on the same 45 checks)
    e = copy.deepcopy(clean)
    e["eval"]["latest"]["verdict_agreement"] = 0.8889 - 0.02  # exactly 2 points down: allowed
    check("verdicts exactly 2 points below baseline pass", status(evaluate(e), "eval_verdict") == "pass")
    e["eval"]["latest"]["verdict_agreement"] = 0.8889 - 0.0201
    check("just over 2 points below baseline fails", status(evaluate(e), "eval_verdict") == "fail")

    e = copy.deepcopy(clean)
    e["eval"]["baseline"]["verdict_agreement"] = 0.86
    e["eval"]["latest"]["verdict_agreement"] = 0.845  # within 2 points of the baseline, but under the floor
    check("the 85% floor applies even within 2 points of the baseline", status(evaluate(e), "eval_verdict") == "fail")

    e = copy.deepcopy(clean)
    e["eval"]["baseline"]["checks"] = 37  # a different sample set: not comparable
    r = evaluate(e)
    check("baseline on other samples: floor only, retrieval is a warning",
          status(r, "eval_verdict") == "pass" and status(r, "eval_retrieval") == "warn")

    e = copy.deepcopy(clean)
    e["eval"]["latest"] = None
    r = evaluate(e)
    check("no evaluation at all: NO-GO on every eval gate",
          r["verdict"] == "NO-GO" and {"eval_fresh", "eval_verdict", "eval_retrieval", "eval_doc_type"} <= set(r["failing"]))

    e = copy.deepcopy(clean)
    e["eval"]["latest"]["false_passes"] = 1  # verdicts well within limits, but one gap passed
    r = evaluate(e)
    check("one false pass is NO-GO even with verdicts within limits",
          r["verdict"] == "NO-GO" and "eval_false_pass" in r["failing"] and status(r, "eval_verdict") == "pass")
    e["eval"]["latest"]["false_passes"] = 0
    check("no false passes: the gate passes", status(evaluate(e), "eval_false_pass") == "pass")
    check("a run from before false passes were counted: no gate (not a fail)",
          all(g["id"] != "eval_false_pass" for g in evaluate(clean)["gates"]))

    from release.readiness import is_false_pass
    check("false pass = got pass where the key has no pass (a list key too)",
          is_false_pass({"expected": "fail", "got": "pass"}) and is_false_pass({"expected": ["fail", "insufficient"], "got": "pass"})
          and not is_false_pass({"expected": "pass", "got": "fail"}) and not is_false_pass({"expected": "fail", "got": "insufficient"}))

    e = copy.deepcopy(clean)
    e["security"]["pip_audit"] = {"ran": False, "note": "not installed"}
    check("pip-audit not run: a warning, not a blocker", status(evaluate(e), "vulns_fixable") == "warn")

    e = copy.deepcopy(clean)
    e["tests"]["suites"][0].update(failed=0, exit_code=1)  # crashed before printing any FAIL line
    check("a test script that crashed counts as failing", status(evaluate(e), "tests_pass") == "fail")

    e = copy.deepcopy(clean)
    for s in e["tests"]["suites"]:
        s["skipped"] = True
    check("no test suite ran: fails", status(evaluate(e), "tests_pass") == "fail")

    # Which eval_runs row is the release's evaluation (scripts/collect_release_evidence.py): only a full main-set
    # run of the default setup. A newer hard-set, subset, other-model or other-backend run must not replace it.
    sys.path.insert(0, str(ROOT / "scripts"))
    from collect_release_evidence import evaluates_shipped_setup
    from config import DEFAULT_LLM_MODEL
    shipped = {"sample_set": "main", "subset": False, "embed_backend": "fastembed", "search_type": "hybrid",
               "llm_model": DEFAULT_LLM_MODEL}
    experiments = {"hard set": {"sample_set": "hard"}, "subset": {"subset": True},
                   "other model": {"llm_model": "qwen/qwen3.8-27b"}, "other backend": {"embed_backend": "st-lora"},
                   "other search": {"search_type": "mmr"},
                   "classification on 120B": {"classify_model": DEFAULT_LLM_MODEL},
                   "column mapping on 120B": {"table_map_model": DEFAULT_LLM_MODEL},
                   "the model on another host": {"llm_host": "deepinfra"}}
    check("the default setup's full main-set run is the release's evaluation (also an old row with no model, "
          "and one routed through OpenRouter to Groq)",
          evaluates_shipped_setup(shipped) and evaluates_shipped_setup({**shipped, "llm_model": None, "sample_set": None})
          and evaluates_shipped_setup({**shipped, "llm_host": "groq"}))
    check("hard-set, subset, other-model, -backend, -search and -host runs are not (nor classification or "
          "mapping on 120B)",
          not any(evaluates_shipped_setup({**shipped, **change}) for change in experiments.values()))

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
