"""Evaluate the testing agent on four public practice websites, by running what it generates.

    python eval/run_eval.py                    # all sites (needs GOOGLE_API_KEY, Chromium, Node)
    python eval/run_eval.py --sites saucedemo  # a subset
    python eval/run_eval.py --rescore          # re-count the saved answers after a change to the checks (no LLM)

Once: `python -m playwright install chromium`, and `npm install` in eval/playwright/.

For each site the real graph runs (analyze -> test cases -> Playwright code -> report). Then:
  - the test cases are counted (the prompt asks for 10) and checked for negative and edge cases;
  - the generated TypeScript is saved as spec files and run with Playwright against the live site, as it is:
    does it load, how many tests are there, how many pass, does it open the right site.
A passing test proves the code works against the real page. A failing one may be a wrong selector or a wrong
guess about how the site behaves: the agent never sees the page's HTML, only its visible text.

The sites are public pages made for test-automation practice. Results: eval/results.json; generated files and
Playwright output: eval/.work/ and eval/playwright/specs/ (not committed).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
WORK = HERE / ".work"
RUNNER = HERE / "playwright"
RESULTS = HERE / "results.json"
sys.path.insert(0, str(ROOT))

from eval.metrics import SITES, code_blocks, count_test_cases, mentions_case_kind, playwright_summary  # noqa: E402


def warm_up(url: str) -> None:
    """Free demo hosts sleep when idle and take most of a minute to answer the first visit: wake the site first."""
    import urllib.request

    try:
        urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=90).read()
    except Exception as e:  # noqa: BLE001
        print(f"  warm-up of {url} failed: {e}")


def run_specs(site: str, blocks: list[str]) -> dict:
    spec_dir = RUNNER / "specs" / site  # inside the runner, so the specs find @playwright/test
    spec_dir.mkdir(parents=True, exist_ok=True)
    for old in spec_dir.glob("*.spec.ts"):
        old.unlink()
    for i, code in enumerate(blocks, 1):
        (spec_dir / f"generated_{i}.spec.ts").write_text(code, encoding="utf-8")
    if not blocks:
        return {"loaded": False, "tests": 0, "passed": 0, "failed": 0, "skipped": 0, "load_errors": ["no code"]}
    warm_up(SITES[site])
    npx = "npx.cmd" if os.name == "nt" else "npx"
    proc = subprocess.run([npx, "playwright", "test"], cwd=RUNNER, capture_output=True, text=True, timeout=1800,
                          env={**os.environ, "SPEC_DIR": str(spec_dir)}, encoding="utf-8", errors="replace")
    (WORK / site / "playwright.json").write_text(proc.stdout, encoding="utf-8")
    try:
        report = json.loads(proc.stdout[proc.stdout.find("{"):])
    except json.JSONDecodeError:
        return {"loaded": False, "tests": 0, "passed": 0, "failed": 0, "skipped": 0,
                "load_errors": [(proc.stdout + proc.stderr)[-500:]]}
    return playwright_summary(report)


def evaluate_site(site: str, url: str) -> dict:
    from langchain_core.callbacks import get_usage_metadata_callback

    import graph

    work = WORK / site
    work.mkdir(parents=True, exist_ok=True)
    os.chdir(work)  # the app writes reports/ next to where it runs
    started = time.time()
    with get_usage_metadata_callback() as usage:
        state = graph.graph.invoke({"url": url})
    seconds = round(time.time() - started, 1)
    tokens = sum(v.get("total_tokens", 0) for v in usage.usage_metadata.values())
    os.chdir(ROOT)

    cases_text = state.get("test_cases", "")
    code_text = state.get("playwright_code", "")
    (work / "test_cases.md").write_text(cases_text, encoding="utf-8")
    (work / "playwright_code.md").write_text(code_text, encoding="utf-8")

    blocks = code_blocks(code_text)
    run = run_specs(site, blocks)
    host = urlparse(url).netloc
    return {
        "site": site,
        "url": url,
        "test_cases": count_test_cases(cases_text),
        "has_negative_cases": mentions_case_kind(cases_text, "negative"),
        "has_edge_cases": mentions_case_kind(cases_text, "edge"),
        "code_blocks": len(blocks),
        "opens_the_right_site": host in code_text,
        "code_loads": run["loaded"],
        "tests_generated": run["tests"],
        "tests_passed": run["passed"],
        "tests_failed": run["failed"],
        "load_errors": run.get("load_errors", [])[:3],
        "report_written": bool(state.get("report_path")) and (work / state["report_path"]).exists(),
        "seconds": seconds,
        "tokens": tokens,
    }


def summarise(sites: list[dict]) -> dict:
    tests = sum(s["tests_generated"] for s in sites)
    return {
        "sites": len(sites),
        "sites_with_10_test_cases": sum(s["test_cases"] == 10 for s in sites),
        "sites_with_negative_and_edge_cases": sum(s["has_negative_cases"] and s["has_edge_cases"] for s in sites),
        "sites_where_code_loads": sum(s["code_loads"] for s in sites),
        "sites_where_code_opens_the_right_site": sum(s["opens_the_right_site"] for s in sites),
        "tests_generated": tests,
        "tests_passed": sum(s["tests_passed"] for s in sites),
        "pass_rate": round(sum(s["tests_passed"] for s in sites) / tests, 3) if tests else 0.0,
        "median_seconds_per_site": sorted(s["seconds"] for s in sites)[len(sites) // 2],
        "mean_tokens_per_site": round(sum(s["tokens"] for s in sites) / len(sites)),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sites", nargs="*", default=list(SITES), choices=list(SITES))
    parser.add_argument("--rescore", action="store_true", help="re-count test cases from the saved answers (no LLM)")
    args = parser.parse_args()
    if args.rescore:
        results = json.loads(RESULTS.read_text(encoding="utf-8"))
        for s in results["sites"]:
            cases_text = (WORK / s["site"] / "test_cases.md").read_text(encoding="utf-8")
            s["test_cases"] = count_test_cases(cases_text)
            s["has_negative_cases"] = mentions_case_kind(cases_text, "negative")
            s["has_edge_cases"] = mentions_case_kind(cases_text, "edge")
        results["summary"] = summarise(results["sites"])
        RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(results["summary"], indent=2))
        return
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if not os.getenv("GOOGLE_API_KEY"):
        raise SystemExit("GOOGLE_API_KEY is not set: put it in .env")
    if not (RUNNER / "node_modules").exists():
        raise SystemExit("run `npm install` in eval/playwright/ first")

    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    by_site = {s["site"]: s for s in results.get("sites", [])}
    for site in args.sites:
        print(f"== {site}")
        by_site[site] = evaluate_site(site, SITES[site])
        print("  " + json.dumps({k: v for k, v in by_site[site].items() if k != "load_errors"}))
    sites = [by_site[s] for s in SITES if s in by_site]
    results = {"model": "gemini-2.5-flash", "summary": summarise(sites), "sites": sites}
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["summary"], indent=2))


if __name__ == "__main__":
    main()
