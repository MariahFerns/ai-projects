"""Runs every sample through the real graph and compares with samples/expected.json.

Each sample file is reviewed on its own (a package of one file), then each evidence package in
samples/packages.json is reviewed as one submission of several files.

Reports, per sample and in total:
- document type correct?
- verdict agreement: the agent's verdict equals the expected one
- retrieval hit rate: the top-k chunks for a check contain the expected passage.
  This is the number stage 2 (embedding fine-tuning) tries to raise.

No feedback, client memory or client report is saved (automated runs aren't assessor opinions). Results go to reports/run_samples_<backend>.json.
Run from the project folder:  .venv\\Scripts\\python scripts\\run_samples.py [file ...]
"""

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
                    SAMPLES_DIR)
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


def run_one(graph, name: str, files: list[str], expected: dict) -> dict:
    """Runs one sample (one file or a package of files) through the whole graph, answering its pauses
    like a person would, then scores it."""
    thread_id = f"sample-{Path(name).stem}-{uuid.uuid4().hex[:6]}"
    package_name = " + ".join(files)
    records.start_run(thread_id, package_name, source="run_samples")

    graph_input = {"files": [{"path": str(SAMPLES_DIR / f), "name": f} for f in files], "file_name": package_name}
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
        checks[check_id] = {
            "expected": exp["verdict"],
            # which file the retrieved chunk with the proving phrase came from (useful for packages)
            "evidence_file": next((c.get("file_name") for c in (r["retrieved"] if r else [])
                                   if phrase in c["text"].lower()), None),
            "got": r["verdict"] if r else None,
            "verdict_ok": bool(r) and r["verdict"] == exp["verdict"],
            "retrieval_hit": bool(r) and any(phrase in c["text"].lower() for c in r["retrieved"]),
            "reason": r["reason"] if r else None,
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
    }


def main() -> None:
    expected = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))
    packages = json.loads((SAMPLES_DIR / "packages.json").read_text(encoding="utf-8"))
    # Every case to run: name -> (files, answer key). Single files first, then the packages.
    cases = {name: ([name], exp) for name, exp in expected.items()}
    cases |= {name: (pkg["files"], pkg) for name, pkg in packages.items()}
    names = sys.argv[1:] or list(cases)
    graph = build_graph(get_checkpointer(), get_store())

    started = time.perf_counter()
    report = {}
    for name in names:
        files, exp = cases[name]
        print(f"\n=== {name}" + (f" ({' + '.join(files)})" if len(files) > 1 else ""))
        r = report[name] = run_one(graph, name, files, exp)
        print(f"doc type: {r['doc_type']} ({'ok' if r['doc_type_ok'] else 'WRONG'})"
              f"{', asked uploader' if r['asked_type'] else ''} | status: {r['status']}")
        for check_id, c in r["checks"].items():
            mark = "ok " if c["verdict_ok"] else "XX "
            hit = "hit " if c["retrieval_hit"] else "MISS"
            where = f"  [{c['evidence_file']}]" if len(files) > 1 and c["evidence_file"] else ""
            print(f"  {mark} {check_id:13} expected {c['expected']:12} got {str(c['got']):12} retrieval {hit}{where}")
            if not c["verdict_ok"]:
                print(f"       reason: {c['reason']}")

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
    wall = time.perf_counter() - started
    # The cost of the run, so models can be compared: tokens, retries, and time. wall_minus_waits takes out the
    # seconds spent sleeping on rate limits (agent/llm.py); Groq's client also retries a 429 itself a couple of
    # times inside a call, so on a low rate limit this still includes some waiting.
    run_cost = {"llm_model": LLM_MODEL, **llm_usage(), "retries": {k: v for k, v in RETRY_STATS.items() if k != "rate_limit_wait_s"},
                "rate_limit_wait_s": round(RETRY_STATS["rate_limit_wait_s"], 1), "wall_s": round(wall, 1),
                "wall_minus_waits_s": round(wall - RETRY_STATS["rate_limit_wait_s"], 1)}
    totals = {"embed_backend": EMBED_BACKEND, "search_type": RETRIEVAL_SEARCH_TYPE,
              **({"mmr_lambda": MMR_LAMBDA} if RETRIEVAL_SEARCH_TYPE == "mmr" else {}),
              **({"hybrid_vector": HYBRID_VECTOR_SEARCH, "bm25_weight": HYBRID_BM25_WEIGHT}
                 if RETRIEVAL_SEARCH_TYPE == "hybrid" else {}),
              "doc_top_k": DOC_TOP_K, **totals_for(list(report.values())),
              "single_files": totals_for(singles), "packages": totals_for(multi),
              "images": totals_for(images), "firewall": totals_for(firewall), "run": run_cost}
    print("\n=== totals")
    for k, v in totals.items():
        if k == "run":
            v = ", ".join(f"{kk} {vv}" for kk, vv in v.items())
        elif isinstance(v, dict):  # the single-file / package / images / firewall breakdown
            v = ", ".join(f"{kk} {vv:.0%}" if isinstance(vv, float) else f"{kk} {vv}" for kk, vv in v.items())
        print(f"  {k}: {v:.0%}" if isinstance(v, float) else f"  {k}: {v}")

    subset = "_subset" if sys.argv[1:] else ""  # a partial run must not overwrite the full report
    # The default search (DEFAULT_RETRIEVAL_SEARCH_TYPE, hybrid) writes the main report, run_samples_fastembed.json,
    # which the release evidence and the regression scenarios read; another search type gets its own file,
    # e.g. run_samples_fastembed_mmr.json
    search = "" if RETRIEVAL_SEARCH_TYPE == DEFAULT_RETRIEVAL_SEARCH_TYPE else f"_{RETRIEVAL_SEARCH_TYPE}"
    # Another LLM (LLM_MODEL in .env) gets its own file too, e.g. run_samples_fastembed_qwen-qwen3.8-27b.json
    model = "" if LLM_MODEL == DEFAULT_LLM_MODEL else "_" + LLM_MODEL.replace("/", "-")
    out = BASE_DIR / "reports" / f"run_samples_{EMBED_BACKEND}{search}{model}{subset}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "totals": totals,
                               "samples": report}, indent=2), encoding="utf-8")
    print(f"\nSaved {out.relative_to(BASE_DIR)}")
    records.record_eval_run(totals, subset=bool(sys.argv[1:]))  # for the Grafana evaluation dashboard
    tracing.flush()  # send the last Langfuse events before the script exits


if __name__ == "__main__":
    main()
