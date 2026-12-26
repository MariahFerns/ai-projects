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

Langfuse (when tracing is on): the answer key is kept as a Langfuse DATASET (pci-precheck-main / -hard /
-independent, one item per sample or package, synced at the start of every run), and each run is recorded
as an EXPERIMENT RUN on it: every case's trace is linked to its item, with item scores (verdict_agreement,
retrieval_hit_rate, doc_type_ok) and run scores. So two runs can be compared item by item in the Langfuse UI
(Datasets -> the dataset -> Runs), each answer one click from its trace. The run is named after the setup
(date, model, route, backend, search); --run-name adds a label, e.g. "found-first". A --resume adds to the
same run. --replay-report FILE records an earlier report as an experiment run without running anything (no
graph, no tokens; its items have scores but no review traces): a baseline to compare a new run with.
--no-langfuse-dataset skips this (the run then goes through the plain loop, as before).
The JSON report, eval_runs and the release gate are unchanged: Langfuse is for looking, not for the gate.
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
                    SAMPLES_DIR, TABLE_MAP_MODEL, CLASSIFY_MODEL, LLM_HOST, LLM_PROVIDER)
from components import metrics, request_context, tracing  # noqa: E402
from release.readiness import is_false_pass  # noqa: E402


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
            # what each ask was answered with, and whether code found its numbers and names (nodes._check_found)
            "found": [{k: f[k] for k in ("ask", "value", "status")} for f in (r or {}).get("found") or []],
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
    # llm_route: straight to Groq or through OpenRouter; llm_host: who ran the model (config.LLM_HOST)
    return {"llm_model": LLM_MODEL, "table_map_model": TABLE_MAP_MODEL, "classify_model": CLASSIFY_MODEL,
            "llm_host": LLM_HOST, "llm_route": LLM_PROVIDER, **llm_usage(),
            "retries": {k: v for k, v in RETRY_STATS.items() if k != "rate_limit_wait_s"},
            "rate_limit_wait_s": round(RETRY_STATS["rate_limit_wait_s"], 1), "wall_s": round(wall, 1),
            "wall_minus_waits_s": round(wall - RETRY_STATS["rate_limit_wait_s"], 1)}


def merge_costs(sessions: list[dict]) -> dict:
    """One run's cost over its sittings (--resume): numbers and retry counts are added up."""
    if len(sessions) == 1:
        return sessions[0]
    total = {"llm_model": sessions[-1]["llm_model"], "table_map_model": sessions[-1].get("table_map_model"),
             "classify_model": sessions[-1].get("classify_model"), "llm_host": sessions[-1].get("llm_host"),
             # every route a sitting took, e.g. "groq+openrouter" for a run finished through OpenRouter
             "llm_route": "+".join(dict.fromkeys(s.get("llm_route") or "groq" for s in sessions)),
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
    parser.add_argument("--run-name", default="", help="a label added to the Langfuse experiment run's name")
    parser.add_argument("--no-langfuse-dataset", action="store_true",
                        help="don't record this run as a Langfuse experiment run")
    parser.add_argument("--replay-report", type=Path, metavar="FILE",
                        help="record an earlier report as a Langfuse experiment run (runs nothing)")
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
    if args.replay_report:
        replay(args, cases)
        return
    out = report_path(args.sample_set, subset=bool(args.names))
    out.parent.mkdir(exist_ok=True)

    report, sessions, langfuse_run = {}, [], {}
    if args.resume and out.exists():
        saved = json.loads(out.read_text(encoding="utf-8"))
        langfuse_run = saved.get("langfuse") or {}  # a resumed run adds to the same experiment run
        report = {n: r for n, r in saved["samples"].items() if n in names}
        sessions = saved.get("sessions") or [saved["totals"]["run"]]
        # One report = one setup: finishing a run on other models, or the same model on another host, would mix
        # their answers in one score. The ROUTE may change: a run that used up Groq's daily requests can be
        # finished through OpenRouter pinned to Groq (same model, same host). Older sessions have no host: Groq.
        now = {"table_map_model": TABLE_MAP_MODEL, "classify_model": CLASSIFY_MODEL, "llm_host": LLM_HOST}
        before = {k: sessions[-1].get(k, "groq" if k == "llm_host" else None) for k in now}
        if before != now:
            sys.exit(f"Can't resume {out.relative_to(BASE_DIR)}: it was made with {before}, this run uses {now}. "
                     "Run it again without --resume.")
        print(f"Resuming {out.relative_to(BASE_DIR)}: {len(report)} of {len(names)} case(s) already done")
    graph = build_graph(get_checkpointer(), get_store())

    started = time.perf_counter()

    def save(complete: bool) -> dict:
        """Writes the report as it stands (after every case, so a stopped run can be resumed)."""
        totals = totals_of(report, cases, merge_costs(sessions + [run_cost(started)]))
        out.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "sample_set": args.sample_set,
                                   "complete": complete, "totals": totals, "samples": report,
                                   **({"langfuse": langfuse_run} if langfuse_run else {}),
                                   "sessions": sessions + [run_cost(started)]}, indent=2), encoding="utf-8")
        return totals

    stopped, ran = False, 0

    def run_case(name: str) -> dict | None:
        """Runs one case, prints it and saves the report; None when a check could not be run (the run stops)."""
        nonlocal stopped, ran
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
            # Usually the daily token limit, but not always: an answer cut off by MAX_TOKENS lands here too
            # (2026-12-26), and waiting for a reset won't fix that. So say which, from the error itself.
            reasons = " ".join(r["checks"][pid]["reason"] for pid in r["could_not_run"] if pid in r["checks"]).lower()
            if "length limit" in reasons or "max completion tokens" in reasons or "max_completion_tokens" in reasons:
                why = "the answer was cut off by the output token cap (config.MAX_TOKENS): raise it, then rerun"
            elif "rate limit" in reasons or "429" in reasons or "tokens per day" in reasons or "requests per day" in reasons:
                why = "the daily limit: run again with --resume once it has reset"
            else:
                why = "see the reason above; run again with --resume once it's fixed"
            print(f"\nSTOPPED: {', '.join(r['could_not_run'])} could not be run ({why}). This case is not saved.")
            stopped = True
            return None
        report[name] = r
        save(complete=False)
        return r

    todo = [n for n in names if n not in report]
    experiment = None if args.no_langfuse_dataset else langfuse_experiment(args, cases, todo, langfuse_run)
    if experiment:
        langfuse_run.update(experiment["run"])
        run_experiment(experiment, run_case, lambda: stopped)
    else:
        for name in todo:
            if run_case(name) is None:
                break

    if not report:
        return
    totals = save(complete=not stopped and all(n in report for n in names))
    print_totals(totals)
    print(f"\nSaved {out.relative_to(BASE_DIR)}" + ("" if not stopped else " (incomplete)"))
    if not stopped and ran:
        # for the Grafana evaluation dashboard and the release gate (which reads only main-set, full, default runs)
        records.record_eval_run(totals, subset=bool(args.names), sample_set=args.sample_set, llm_model=LLM_MODEL)
    tracing.flush()  # send the last Langfuse events before the script exits


# ---------- Langfuse: the answer key as a dataset, each run as an experiment run ----------

def langfuse_experiment(args, cases: dict, todo: list[str], resumed: dict) -> dict | None:
    """Syncs the answer key into the Langfuse dataset and returns what run_experiment needs, or None when tracing is
    off or Langfuse can't be reached (the run then goes on without it: Langfuse must never stop an evaluation)."""
    client = tracing.get_langfuse()
    if client is None or not todo:
        return None
    dataset = f"pci-precheck-{args.sample_set}"
    try:
        client.create_dataset(name=dataset, description=f"The answer key of samples/{'' if args.sample_set == 'main' else args.sample_set + '/'}"
                              "expected.json and packages.json: one item per sample file or evidence package",
                              metadata={"sample_set": args.sample_set})
        for case, (files, exp) in cases.items():  # upserts by id: a changed answer key updates its item
            client.create_dataset_item(
                dataset_name=dataset, id=f"{dataset}-{case}",
                input={"case": case, "files": files},
                expected_output={"doc_type": exp["doc_type"],
                                 "verdicts": {cid: c["verdict"] for cid, c in exp["checks"].items()}},
                metadata={"case": case, "package": len(files) > 1})
        items = {item.input["case"]: item for item in client.get_dataset(dataset).items}
    except Exception as exc:  # noqa: BLE001
        print(f"Langfuse dataset {dataset} not synced ({exc}); this run is not recorded as an experiment run.")
        return None
    name = resumed.get("run") or " · ".join(filter(None, [
        f"{datetime.now():%Y-%m-%d %H:%M}", f"{LLM_MODEL.split('/')[-1]} via {LLM_PROVIDER}",
        f"{EMBED_BACKEND}/{RETRIEVAL_SEARCH_TYPE}", "subset" if args.names else "", args.run_name]))
    print(f"Langfuse: dataset {dataset} ({len(items)} items), experiment run \"{name}\"")
    return {"client": client, "dataset": dataset, "items": [items[n] for n in todo if n in items],
            "run": {"dataset": dataset, "run": name},
            "metadata": {"llm_model": LLM_MODEL, "llm_route": LLM_PROVIDER, "llm_host": LLM_HOST,
                         "classify_model": CLASSIFY_MODEL, "table_map_model": TABLE_MAP_MODEL,
                         "embed_backend": EMBED_BACKEND, "search_type": RETRIEVAL_SEARCH_TYPE}}


def replay(args, cases: dict) -> None:
    """--replay-report: an earlier report as an experiment run, named after its own date and setup."""
    saved = json.loads(args.replay_report.read_text(encoding="utf-8"))
    run, totals = saved["totals"].get("run", {}), saved["totals"]
    label = " · ".join(filter(None, [
        saved["run_at"][:16].replace("T", " "), f"{(run.get('llm_model') or LLM_MODEL).split('/')[-1]} via "
        f"{run.get('llm_route') or 'groq'}", f"{totals.get('embed_backend')}/{totals.get('search_type')}",
        args.run_name, "replayed from its report"]))
    todo = [n for n in saved["samples"] if n in cases]
    experiment = langfuse_experiment(args, cases, todo, {"run": label})
    if not experiment:
        sys.exit("Langfuse is off or unreachable: nothing to replay into.")
    experiment["metadata"] |= {"replayed_from": args.replay_report.name, "llm_route": run.get("llm_route") or "groq",
                               "embed_backend": str(totals.get("embed_backend")),
                               "search_type": str(totals.get("search_type"))}
    experiment["metadata"] |= {k: str(run[k]) for k in ("llm_model", "llm_host", "classify_model", "table_map_model")
                               if run.get(k)}
    run_experiment(experiment, lambda name: saved["samples"][name], lambda: False)
    print(f"Recorded {len(todo)} cases of {args.replay_report.name} as \"{label}\"")


def run_experiment(experiment: dict, run_case, is_stopped) -> None:
    """The cases, one at a time (max_concurrency=1: Groq's rate limits, and run_case saves the report after each),
    as one Langfuse experiment run. Each case's graph runs inside its item's trace, so the review's spans are
    linked to the dataset item. After a stop (the daily limit), the remaining items are left for --resume."""
    from langfuse import Evaluation

    failed = []

    def task(*, item, **kwargs):
        if is_stopped() or failed:
            return None
        try:
            r = run_case(item.input["case"])
        except Exception as exc:  # re-raised after the run, so the script still fails as it did
            failed.append(exc)
            raise
        return r and {"doc_type": r["doc_type"], "doc_type_ok": r["doc_type_ok"], "status": r["status"],
                      "thread_id": r["thread_id"],
                      "checks": {cid: {k: c[k] for k in ("expected", "got", "verdict_ok", "retrieval_hit")}
                                 for cid, c in r["checks"].items()}}

    def case_scores(*, output, **kwargs):
        if not output:
            return []
        scores = [Evaluation(name="doc_type_ok", value=1.0 if output["doc_type_ok"] else 0.0)]
        checks = output["checks"]
        if checks:  # (a blank or unsupported document has none)
            wrong = "; ".join(f"{cid}: expected {c['expected']}, got {c['got']}" for cid, c in checks.items()
                              if not c["verdict_ok"])
            scores += [Evaluation(name="verdict_agreement", comment=wrong or None,
                                  value=sum(c["verdict_ok"] for c in checks.values()) / len(checks)),
                       Evaluation(name="retrieval_hit_rate",
                                  value=sum(c["retrieval_hit"] for c in checks.values()) / len(checks))]
        return scores

    def run_scores(*, item_results, **kwargs):  # this sitting's cases (a --resume sitting scores its own)
        checks = [c for res in item_results if res.output for c in res.output["checks"].values()]
        if not checks:
            return []
        cases = sum(1 for res in item_results if res.output)
        return [Evaluation(name="verdict_agreement", value=sum(c["verdict_ok"] for c in checks) / len(checks),
                           comment=f"{len(checks)} checks over {cases} cases"),
                Evaluation(name="retrieval_hit_rate", value=sum(c["retrieval_hit"] for c in checks) / len(checks))]

    experiment["client"].run_experiment(
        name=experiment["dataset"], run_name=experiment["run"]["run"], data=experiment["items"], task=task,
        description="scripts/run_samples.py against the answer key", evaluators=[case_scores],
        run_evaluators=[run_scores], max_concurrency=1, metadata=experiment["metadata"])
    if failed:
        raise failed[0]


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
            "false_passes": sum(is_false_pass(c) for c in checks),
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
            "spreadsheets": totals_for(spreadsheets), "by_doc_type": by_doc_type,
            "found_values": found_values(report), "run": cost}


def found_values(report: dict) -> dict:
    """How the asks' values came out over the scored checks: verified / unchecked (no number or name to check) /
    unverified / not_stated. Display only (no verdict uses them), measured so a drift shows."""
    statuses = [f["status"] for r in report.values() for c in r["checks"].values() for f in c.get("found", [])]
    return {s: statuses.count(s) for s in ("verified", "unchecked", "unverified", "not_stated")}


def print_totals(totals: dict) -> None:
    def short(group: dict) -> str:
        return ", ".join(f"{k} {v:.0%}" if isinstance(v, float) else f"{k} {v}" for k, v in group.items())
    print("\n=== totals")
    for k, v in totals.items():
        if k == "run":
            v = ", ".join(f"{kk} {vv}" for kk, vv in v.items())
        elif k == "by_doc_type":
            v = "".join(f"\n    {t}: {short(g)}" for t, g in v.items())
        elif k == "found_values":
            v = ", ".join(f"{kk} {vv}" for kk, vv in v.items())
        elif isinstance(v, dict):  # the single-file / package / images / firewall / spreadsheets breakdown
            v = short(v)
        print(f"  {k}: {v:.0%}" if isinstance(v, float) else f"  {k}: {v}")


if __name__ == "__main__":
    main()
