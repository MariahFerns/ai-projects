"""Runs every sample through the real graph and compares with samples/expected.json.

Each sample file is reviewed on its own (a package of one file), then each evidence package in
samples/packages.json is reviewed as one submission of several files.

Reports, per sample and in total:
- document type correct?
- verdict agreement: the agent's verdict equals the expected one
- retrieval hit rate: the top-k chunks for a check contain the expected passage.
  This is the number stage 2 (embedding fine-tuning) tries to raise.

No feedback, client memory or client report is saved (automated runs aren't assessor opinions). Results go to reports/run_samples_<backend>.json.
Run from the project folder:  .venv\\Scripts\\python scripts\\run_samples.py [file ...] [--set hard] [--resume]

--set hard   the hard set in samples/hard/ (scripts/generate_hard_samples.py): realistic, harder evidence.
             Its report gets a _hard suffix and its eval_runs row sample_set 'hard', so the release gate,
             which reads the main set, is not affected.
--resume     the report is saved after every case; --resume skips the cases already in it. A full hard-set
             run needs more tokens than Groq's daily limit, so it is done in two sittings.
A case where a check could not be run (usually the daily token limit) is not saved, and the run stops:
rerun with --resume once the limit has reset.
"""

import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

# Scripts live in scripts/, but import from the project folder (agent, config, ...): add the
# project folder (parents[1] = one level up from this file) to Python's import path.
# The "# noqa: E402" comments tell the linter these late imports are intentional.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from langgraph.types import Command  # noqa: E402

from agent.graph import build_graph  # noqa: E402
from agent.llm import RETRY_STATS  # noqa: E402
from config import (BASE_DIR, DEFAULT_LLM_MODEL, DEFAULT_RETRIEVAL_SEARCH_TYPE, DOC_TOP_K, EMBED_BACKEND,  # noqa: E402
                    HYBRID_BM25_WEIGHT, HYBRID_VECTOR_SEARCH, LLM_MODEL, MMR_LAMBDA, RETRIEVAL_SEARCH_TYPE,
                    SAMPLES_DIR, TABLE_MAP_MODEL)
from components import metrics, request_context, tracing  # noqa: E402


def llm_usage() -> dict:
    """Tokens, calls and seconds inside LLM calls so far, from the Prometheus counters every LLM call updates
    (components/metrics.LlmMetrics, attached to every run by tracing.run_config)."""
    def total(metric, suffix: str, **labels) -> float:
        return sum(s.value for m in metric.collect() for s in m.samples
                   if s.name.endswith(suffix) and all(s.labels.get(k) == v for k, v in labels.items()))
    return {"input_tokens": int(total(metrics.LLM_TOKENS, "_total", kind="prompt")),
            "output_tokens": int(total(metrics.LLM_TOKENS, "_total", kind="completion")),
            "llm_calls": int(total(metrics.LLM_CALLS, "_total", outcome="ok")),
            "llm_call_seconds": round(total(metrics.LLM_SECONDS, "_sum"), 1)}
from storage import pg_records as records  # noqa: E402
from storage.postgres_store import get_checkpointer, get_store  # noqa: E402


SAMPLE_SETS = {"main": SAMPLES_DIR, "hard": SAMPLES_DIR / "hard", "independent": SAMPLES_DIR / "independent"}
COULD_NOT_RUN = "Check could not be run"  # agent/nodes.run_precheck's reason when a check raised


def run_one(graph, name: str, files: list[str], expected: dict, sample_dir: Path = SAMPLES_DIR) -> dict:
    """Runs one sample (one file or a package of files) through the whole graph, answering its pauses
    like a person would, then scores it."""
    thread_id = f"sample-{Path(name).stem}-{uuid.uuid4().hex[:6]}"
    package_name = " + ".join(files)
    records.start_run(thread_id, package_name, source="run_samples")

    graph_input = {"files": [{"path": str(sample_dir / f), "name": f} for f in files], "file_name": package_name}
    # One recorded request per sample (components/request_context.py), so its LLM calls and guardrail events
    # share a request id in the trail, like a review started from the app
    with request_context.request("start", "script", thread_id=thread_id, user_name="run_samples"):
        # remember=False: automated runs must not become client history. Built inside the request, so
        # run_config picks up its id for the Langfuse trace and the LLM-call rows
        config = tracing.run_config(thread_id, source="run_samples", extra={"remember": False})
        result = graph.invoke(graph_input, config)
        asked_type = False
        # invoke() returns when the graph pauses; a pause shows up as result["__interrupt__"].
        # Answer it and resume, until the run finishes (the same thing the app does with buttons).
        while "__interrupt__" in result:
            payload = result["__interrupt__"][0].value
            if payload["type"] == "confirm_doc_type":
                asked_type, answer = True, expected["doc_type"]  # answer as the uploader would
            elif payload["type"] == "report_request":
                answer = {"skip": True}  # no client report in automated runs (scripts/test_report.py tests it)
            else:
                answer = []  # review: no ratings from an automated run
            result = graph.invoke(Command(resume=answer), config)

    # Score against the answer key: for each expected check, did we get the same verdict, and was the
    # proving phrase in one of the retrieved chunks? (A wrong verdict with a MISS = a retrieval problem.)
    by_id = {r["precheck_id"]: r for r in result.get("checked_results", [])}
    checks = {}
    for check_id, exp in expected["checks"].items():
        r = by_id.get(check_id)
        phrase = exp["evidence_contains"].lower()
        # The hard set may accept more than one verdict (["fail", "insufficient"]: evidence simply missing,
        # and both answers send the check to a person)
        accepted = exp["verdict"] if isinstance(exp["verdict"], list) else [exp["verdict"]]
        checks[check_id] = {
            "expected": "/".join(accepted),
            # which file the retrieved chunk with the proving phrase came from (useful for packages)
            "evidence_file": next((c.get("file_name") for c in (r["retrieved"] if r else [])
                                   if phrase in c["text"].lower()), None),
            "got": r["verdict"] if r else None,
            "verdict_ok": bool(r) and r["verdict"] in accepted,
            "retrieval_hit": bool(r) and any(phrase in c["text"].lower() for c in r["retrieved"]),
            "reason": r["reason"] if r else None,
            # the row-by-row table check, when the check had one: rows read by code and rows flagged
            **({"table": {k: r["table_check"][k] for k in ("rows_checked", "flagged_count", "strict")}}
               if r and r.get("table_check") else {}),
        }
    # Langfuse: the sample's scores on its session, so traces can be filtered by how well they did
    if checks:
        tracing.score(thread_id, "verdict_agreement", sum(c["verdict_ok"] for c in checks.values()) / len(checks))
        tracing.score(thread_id, "retrieval_hit_rate", sum(c["retrieval_hit"] for c in checks.values()) / len(checks))
    return {
        "files": files,
        "thread_id": thread_id,
        "doc_type": result.get("doc_type"),
        "doc_type_ok": result.get("doc_type") == expected["doc_type"],
        "asked_type": asked_type,
        "status": result["summary"]["status"],
        "checks": checks,
        # A check that raised (e.g. the daily token limit) is scored "insufficient", which would count as a
        # wrong verdict: main() doesn't keep such a case
        "could_not_run": [r["precheck_id"] for r in result.get("checked_results", [])
                          if (r.get("reason") or "").startswith(COULD_NOT_RUN)],
    }


def report_path(sample_set: str, subset: bool) -> Path:
    """reports/run_samples_<backend>[_<search>][_<model>][_hard][_subset].json.
    The default search (DEFAULT_RETRIEVAL_SEARCH_TYPE, hybrid) and model on the main set write the main report,
    run_samples_fastembed.json, which the release evidence and the regression scenarios read. Anything else gets
    its own file, e.g. run_samples_fastembed_mmr.json or run_samples_fastembed_qwen-qwen3.8-27b.json, and a
    partial run never overwrites a full one."""
    search = "" if RETRIEVAL_SEARCH_TYPE == DEFAULT_RETRIEVAL_SEARCH_TYPE else f"_{RETRIEVAL_SEARCH_TYPE}"
    model = "" if LLM_MODEL == DEFAULT_LLM_MODEL else "_" + LLM_MODEL.replace("/", "-")
    hard = "" if sample_set == "main" else f"_{sample_set}"
    return BASE_DIR / "reports" / f"run_samples_{EMBED_BACKEND}{search}{model}{hard}{'_subset' if subset else ''}.json"


def run_cost(started: float) -> dict:
    """The cost of this sitting, so models can be compared: tokens, retries, and time. wall_minus_waits takes out
    the seconds spent sleeping on rate limits (agent/llm.py); Groq's client also retries a 429 itself a couple of
    times inside a call, so on a low rate limit this still includes some waiting."""
    wall = time.perf_counter() - started
    return {"llm_model": LLM_MODEL, "table_map_model": TABLE_MAP_MODEL, **llm_usage(),
            "retries": {k: v for k, v in RETRY_STATS.items() if k != "rate_limit_wait_s"},
            "rate_limit_wait_s": round(RETRY_STATS["rate_limit_wait_s"], 1), "wall_s": round(wall, 1),
            "wall_minus_waits_s": round(wall - RETRY_STATS["rate_limit_wait_s"], 1)}


def merge_costs(sessions: list[dict]) -> dict:
    """One run's cost over its sittings (--resume): numbers and retry counts are added up."""
    if len(sessions) == 1:
        return sessions[0]
    total = {"llm_model": sessions[-1]["llm_model"], "table_map_model": sessions[-1].get("table_map_model"),
             "sittings": len(sessions)}
    for s in sessions:
        for k, v in s.items():
            if k == "retries":
                total.setdefault("retries", {})
                for kk, vv in v.items():
                    total["retries"][kk] = total["retries"].get(kk, 0) + vv
            elif isinstance(v, (int, float)) and k != "sittings":
                total[k] = round(total.get(k, 0) + v, 1)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="only these samples or packages (a subset run)")
    parser.add_argument("--set", dest="sample_set", choices=sorted(SAMPLE_SETS), default="main")
    parser.add_argument("--resume", action="store_true", help="skip the cases already in this run's report")
    args = parser.parse_args()
    # Printed reasons are the model's words: on 2026-12-10 one held a non-breaking hyphen (U+2011), and with the
    # output going to a file Windows' default codepage couldn't encode it; the crash lost a case that had run.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sample_dir = SAMPLE_SETS[args.sample_set]

    expected = json.loads((sample_dir / "expected.json").read_text(encoding="utf-8"))
    packages = json.loads((sample_dir / "packages.json").read_text(encoding="utf-8"))
    # Every case to run: name -> (files, answer key). Single files first, then the packages.
    cases = {name: ([name], exp) for name, exp in expected.items()}
    cases |= {name: (pkg["files"], pkg) for name, pkg in packages.items()}
    names = args.names or list(cases)
    out = report_path(args.sample_set, subset=bool(args.names))
    out.parent.mkdir(exist_ok=True)

    report, sessions = {}, []
    if args.resume and out.exists():
        saved = json.loads(out.read_text(encoding="utf-8"))
        report = {n: r for n, r in saved["samples"].items() if n in names}
        sessions = saved.get("sessions") or [saved["totals"]["run"]]
        print(f"Resuming {out.relative_to(BASE_DIR)}: {len(report)} of {len(names)} case(s) already done")
    graph = build_graph(get_checkpointer(), get_store())

    started = time.perf_counter()

    def save(complete: bool) -> dict:
        """Writes the report as it stands (after every case, so a stopped run can be resumed)."""
        totals = totals_of(report, cases, merge_costs(sessions + [run_cost(started)]))
        out.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "sample_set": args.sample_set,
                                   "complete": complete, "totals": totals, "samples": report,
                                   "sessions": sessions + [run_cost(started)]}, indent=2), encoding="utf-8")
        return totals

    stopped, ran = False, 0
    for name in names:
        if name in report:
            continue
        ran += 1
        files, exp = cases[name]
        print(f"\n=== {name}" + (f" ({' + '.join(files)})" if len(files) > 1 else ""))
        r = run_one(graph, name, files, exp, sample_dir)
        print(f"doc type: {r['doc_type']} ({'ok' if r['doc_type_ok'] else 'WRONG'})"
              f"{', asked uploader' if r['asked_type'] else ''} | status: {r['status']}")
        for check_id, c in r["checks"].items():
            mark = "ok " if c["verdict_ok"] else "XX "
            hit = "hit " if c["retrieval_hit"] else "MISS"
            where = f"  [{c['evidence_file']}]" if len(files) > 1 and c["evidence_file"] else ""
            table = (f"  table {c['table']['flagged_count']}/{c['table']['rows_checked']} rows flagged"
                     if c.get("table") else "")
            print(f"  {mark} {check_id:13} expected {c['expected']:12} got {str(c['got']):12} retrieval {hit}{where}"
                  f"{table}")
            if not c["verdict_ok"]:
                print(f"       reason: {c['reason']}")
        if r["could_not_run"]:
            print(f"\nSTOPPED: {', '.join(r['could_not_run'])} could not be run (the daily token limit?). This case is "
                  f"not saved; run again with --resume once the limit has reset.")
            stopped = True
            break
        report[name] = r
        save(complete=False)

    if not report:
        return
    totals = save(complete=not stopped and all(n in report for n in names))
    print_totals(totals)
    print(f"\nSaved {out.relative_to(BASE_DIR)}" + ("" if not stopped else " (incomplete)"))
    if not stopped and ran:
        # for the Grafana evaluation dashboard and the release gate (which reads only main-set, full, default runs)
        records.record_eval_run(totals, subset=bool(args.names), sample_set=args.sample_set, llm_model=LLM_MODEL)
    tracing.flush()  # send the last Langfuse events before the script exits


def totals_of(report: dict, cases: dict, cost: dict) -> dict:
    """The headline numbers over everything, and over groups of cases."""

    def totals_for(rows: list[dict]) -> dict:
        """The three headline numbers over a group of results (all, single files or packages).
        Python counts True as 1, so sum() of booleans counts the successes."""
        checks = [c for r in rows for c in r["checks"].values()]
        return {
            "documents": len(rows),
            "doc_type_accuracy": sum(r["doc_type_ok"] for r in rows) / len(rows) if rows else None,
            "checks": len(checks),
            "verdict_agreement": sum(c["verdict_ok"] for c in checks) / len(checks) if checks else None,
            "retrieval_hit_rate": sum(c["retrieval_hit"] for c in checks) / len(checks) if checks else None,
        }

    # Totals over everything, plus single files and packages separately
    # (the single-file numbers are the ones comparable with reports/stage1_baseline.json)
    singles = [r for r in report.values() if len(r["files"]) == 1]
    multi = [r for r in report.values() if len(r["files"]) > 1]
    images = [r for r in report.values() if any(f.lower().endswith((".png", ".jpg", ".jpeg")) for f in r["files"])]
    firewall = [r for name, r in report.items() if cases[name][1]["doc_type"] == "firewall_ruleset"]
    spreadsheets = [r for r in report.values() if any(f.lower().endswith((".xlsx", ".csv")) for f in r["files"])]
    doc_types = sorted({str(cases[name][1]["doc_type"]) for name in report})
    by_doc_type = {t: totals_for([r for n, r in report.items() if str(cases[n][1]["doc_type"]) == t]) for t in doc_types}
    return {"embed_backend": EMBED_BACKEND, "search_type": RETRIEVAL_SEARCH_TYPE,
            **({"mmr_lambda": MMR_LAMBDA} if RETRIEVAL_SEARCH_TYPE == "mmr" else {}),
            **({"hybrid_vector": HYBRID_VECTOR_SEARCH, "bm25_weight": HYBRID_BM25_WEIGHT}
               if RETRIEVAL_SEARCH_TYPE == "hybrid" else {}),
            "doc_top_k": DOC_TOP_K, **totals_for(list(report.values())),
            "single_files": totals_for(singles), "packages": totals_for(multi),
            "images": totals_for(images), "firewall": totals_for(firewall),
            "spreadsheets": totals_for(spreadsheets), "by_doc_type": by_doc_type, "run": cost}


def print_totals(totals: dict) -> None:
    def short(group: dict) -> str:
        return ", ".join(f"{k} {v:.0%}" if isinstance(v, float) else f"{k} {v}" for k, v in group.items())
    print("\n=== totals")
    for k, v in totals.items():
        if k == "run":
            v = ", ".join(f"{kk} {vv}" for kk, vv in v.items())
        elif k == "by_doc_type":
            v = "".join(f"\n    {t}: {short(g)}" for t, g in v.items())
        elif isinstance(v, dict):  # the single-file / package / images / firewall / spreadsheets breakdown
            v = short(v)
        print(f"  {k}: {v:.0%}" if isinstance(v, float) else f"  {k}: {v}")


if __name__ == "__main__":
    main()
