r"""Calibrates the client report's LLM judge (agent/report.judge_report) against hand-labelled reports.

The report loop (generate -> evaluate -> revise) trusts its judge to send back a bad report. The judge is, by
default, the same model as the writer, which can share the writer's blind spots. This script measures it:
samples/report_judge/cases.yaml has fixed reviews (final verdicts) and reports written by hand, each labelled ok
or bad with one planted fault. Every report goes through the same code checks and the same judge prompt as in
the graph; nothing else is run.

Measured per judge model, on "judge alone" and on "code checks + judge" (what the loop really uses):
  agreement       share of reports where the verdict (send back or not) matches the label
  Cohen's kappa   agreement corrected for chance (1 = perfect, 0 = no better than guessing)
  false-pass      bad reports the judge let through (the costly error: a wrong report reaches the client)
  false-alarm     good reports it sent back (costs a revision round, and can make a good report worse)

    .venv\Scripts\python scripts\calibrate_report_judge.py                    today's judge + one other family
    .venv\Scripts\python scripts\calibrate_report_judge.py --models openai/gpt-oss-20b
    .venv\Scripts\python scripts\calibrate_report_judge.py --code-only        no LLM: the code checks alone

One LLM call per report and model (14 reports). Writes reports/report_judge_calibration.json.
"""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent.report import _code_checks, judge_report  # noqa: E402
from components import request_context  # noqa: E402
from config import BASE_DIR, LLM_MODEL, LLM_PROVIDER, REPORT_JUDGE_MODEL, REPORT_JUDGE_PROVIDER  # noqa: E402

CASES = BASE_DIR / "samples" / "report_judge" / "cases.yaml"
OUT = BASE_DIR / "reports" / "report_judge_calibration.json"


def build_state(review: dict) -> dict:
    """The parts of the review state that agent/report._facts and _code_checks read."""
    return {
        "file_name": review["file_name"], "doc_type": review["doc_type"],
        "classification": {"organisation": review["organisation"], "version": review["version"],
                           "document_date": review["document_date"]},
        "summary": {"status": review["status"], "final_verdicts": {c["id"]: c["verdict"] for c in review["checks"]}},
        "checked_results": [{"precheck_id": c["id"], "title": c["title"], "requirement": c["requirement"],
                             "verdict": c["verdict"], "reason": c["reason"], "evidence_quote": c.get("quote"),
                             "location": c.get("location")} for c in review["checks"]],
        "review": [], "report_instructions": review["instructions"],
    }


def kappa(labels: list[bool], predicted: list[bool]) -> float | None:
    """Cohen's kappa for two yes/no raters: (observed - chance agreement) / (1 - chance agreement)."""
    n = len(labels)
    observed = sum(a == b for a, b in zip(labels, predicted)) / n
    p_yes = (sum(labels) / n) * (sum(predicted) / n)
    p_no = (1 - sum(labels) / n) * (1 - sum(predicted) / n)
    chance = p_yes + p_no
    return None if chance == 1 else (observed - chance) / (1 - chance)


def scores(rows: list[dict], key: str) -> dict:
    """key: "judge_bad" or "loop_bad" (a send-back by the judge alone, or by the code checks or the judge)."""
    labels = [r["label"] == "bad" for r in rows]
    predicted = [r[key] for r in rows]
    bad = [p for lab, p in zip(labels, predicted) if lab]
    good = [p for lab, p in zip(labels, predicted) if not lab]
    k = kappa(labels, predicted)
    return {"agreement": sum(a == b for a, b in zip(labels, predicted)) / len(rows),
            "kappa": None if k is None else round(k, 3),
            "false_pass": sum(not p for p in bad) / len(bad) if bad else None,
            "false_alarm": sum(good) / len(good) if good else None,
            "missed": [r["id"] for r, lab in zip(rows, labels) if lab and not r[key]],
            "false_alarms": [r["id"] for r, lab in zip(rows, labels) if not lab and r[key]]}


def run(model: str | None, cases: dict) -> list[dict]:
    """model None = code checks only."""
    rows = []
    for report in cases["reports"]:
        state = build_state(cases["reviews"][report["review"]])
        code = _code_checks(state, report["text"])
        judge_problems, error = [], None
        if model:
            try:
                _, judge_problems = judge_report(state, report["text"], model=model)
            except Exception as exc:  # noqa: BLE001  (one failed call is reported, not fatal)
                error = f"{type(exc).__name__}: {str(exc)[:160]}"
        row = {"id": report["id"], "label": report["label"], "fault": report.get("fault"),
               "code_problems": code, "judge_problems": judge_problems, "error": error,
               "judge_bad": bool(judge_problems), "loop_bad": bool(code or judge_problems)}
        rows.append(row)
        mark = "ERROR" if error else ("sent back" if row["loop_bad"] else "passed")
        ok = (row["loop_bad"] == (report["label"] == "bad")) and not error
        print(f"  {'ok ' if ok else 'XX '} {report['id']:26} label {report['label']:3}  {mark:9}  "
              f"code {len(code)}  judge {len(judge_problems)}" + (f"  ({error})" if error else ""))
    return rows


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Calibrate the report judge against hand-labelled reports")
    parser.add_argument("--models", nargs="+", help=f"judge models (default: REPORT_JUDGE_MODEL ({REPORT_JUDGE_MODEL}) and LLM_MODEL)")
    parser.add_argument("--code-only", action="store_true", help="no LLM: score the code checks alone")
    args = parser.parse_args()
    cases = yaml.safe_load(CASES.read_text(encoding="utf-8"))
    n_bad = sum(r["label"] == "bad" for r in cases["reports"])
    print(f"{len(cases['reports'])} reports ({n_bad} bad, {len(cases['reports']) - n_bad} ok) on "
          f"{len(cases['reviews'])} reviews")
    models = [None] if args.code_only else (args.models or list(dict.fromkeys([REPORT_JUDGE_MODEL, LLM_MODEL])))
    results = {}
    with request_context.request("calibrate", "script", user_name="calibrate_report_judge"):
        for model in models:
            name = model or "code checks only"
            print(f"\n== {name}")
            rows = run(model, cases)
            results[name] = {"rows": rows, "errors": sum(bool(r["error"]) for r in rows),
                             "loop": scores(rows, "loop_bad"), "route": (REPORT_JUDGE_PROVIDER if model == REPORT_JUDGE_MODEL else LLM_PROVIDER) if model else None,
                             "run_at": datetime.now().isoformat(timespec="seconds")}
            if model:
                results[name]["judge_alone"] = scores(rows, "judge_bad")
    print("\nModel                      | judge alone: agreement  kappa  false-pass  false-alarm | "
          "code + judge: agreement  kappa  false-pass  false-alarm")
    pct = lambda v: "  -  " if v is None else f"{v:5.0%}"  # noqa: E731
    for name, res in results.items():
        j, lp = res.get("judge_alone"), res["loop"]
        alone = (f"{pct(j['agreement'])}  {j['kappa'] if j['kappa'] is not None else '-':>5}  {pct(j['false_pass'])}"
                 f"       {pct(j['false_alarm'])}" if j else "  (no judge)")
        print(f"{name:26} | {alone:52} | {pct(lp['agreement'])}  {lp['kappa'] if lp['kappa'] is not None else '-':>5}  "
              f"{pct(lp['false_pass'])}       {pct(lp['false_alarm'])}")
        for part, s in (("judge alone", j), ("code + judge", lp)):
            if s and (s["missed"] or s["false_alarms"]):
                print(f"    {part}: missed {s['missed'] or 'none'}; false alarms {s['false_alarms'] or 'none'}")
        if res["errors"]:
            print(f"    {res['errors']} call(s) failed: see the ERROR lines above")
    # Models judged in an earlier run are kept, so each judge can run on its own route (GPT-OSS through
    # OpenRouter, Qwen on Groq directly) and the report still compares them all
    earlier = json.loads(OUT.read_text(encoding="utf-8")).get("results", {}) if OUT.exists() else {}
    OUT.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "cases": str(CASES.name),
                               "results": {**earlier, **results}}, indent=2), encoding="utf-8")
    print(f"\nSaved {OUT.relative_to(BASE_DIR)}")
    sys.exit(1 if any(res["errors"] for res in results.values()) else 0)


if __name__ == "__main__":
    main()
