"""Evaluate the pipeline's three generating agents on four stories for a small fictional web shop.

    python eval/run_eval.py --automation-python <python with pytest-playwright>
    python eval/run_eval.py --automation-python ... --stories DEMO-1 SHIP-3   # a subset
    python eval/run_eval.py --automation-python ... --check-fixture           # only the hand-written reference tests
    python eval/run_eval.py --rescore     # re-apply the checks to the saved outputs in eval/.work (no LLM calls)

For each story the real agents run in order, without the human gates (so this measures first drafts):
spike_agent -> testcase_agent -> automation_agent. Their RAG context comes from the fixture in eval/fixture/
(shop code, architecture notes, wiki pages, an automation repo with conftest, settings and a page object), indexed
into a throwaway Chroma folder. Then:
  - the spike is checked for every acceptance criterion (AC-1..AC-n);
  - the test cases are checked for traceability, for negative and edge cases, and by an LLM judge from another
    model family (does some case really test each criterion?);
  - the generated scripts are compiled, collected by pytest, and RUN against the shop;
  - they are run again on a copy of the shop with one planted bug (eval/fixture/mutants/<bug>/): a good suite fails.
    The bugs live outside the shop's code, so nothing the agents read gives them away.

Needs GROQ_API_KEY in .env, and a Python with pytest + pytest-playwright (+ `playwright install chromium`) for the
generated tests. Results: eval/results.json. Generated files: eval/.work/ (not committed).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FIXTURE = HERE / "fixture"
WORK = HERE / ".work"
RESULTS = HERE / "results.json"

PIPELINE_MODEL = "openai/gpt-oss-120b"
JUDGE_MODEL = "qwen/qwen3.8-27b"  # a different model family from the one being judged

# Point the pipeline at throwaway folders BEFORE config is imported (config reads the environment once)
os.environ.setdefault("GROQ_MODEL", PIPELINE_MODEL)
os.environ["CHROMA_DIR"] = str(WORK / "chroma")
os.environ["AUTOMATION_REPO_PATH"] = str(WORK / "automation_repo")
os.environ["AUTOMATION_REPO_URL"] = ""
os.environ["AUTOMATION_TESTS_DIR"] = "tests"
sys.path.insert(0, str(ROOT))


from eval.metrics import STORIES, ac_count, ac_ids_in, case_mix, count_tests, parse_judge  # noqa: E402


# ---------------------------------------------------------------- setup
def run(args: list[str], cwd: Path, env: dict | None = None, timeout: int = 900) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True,
                          timeout=timeout)


def fresh_automation_repo() -> Path:
    repo = Path(os.environ["AUTOMATION_REPO_PATH"])
    if repo.exists():
        shutil.rmtree(repo, onerror=lambda f, p, e: (os.chmod(p, 0o700), f(p)))
    shutil.copytree(FIXTURE / "automation_repo", repo)
    run(["git", "init", "-q", "-b", "main"], repo)
    run(["git", "add", "-A"], repo)
    run(["git", "-c", "user.name=eval", "-c", "user.email=eval@example.invalid", "commit", "-q", "-m", "base"], repo)
    return repo


def build_index(repo: Path) -> None:
    import config
    from ingestion.chunker import chunk_markdown
    from ingestion.code_loader import chunk_code_repo
    from ingestion.docs_loader import load_docs
    from rag.retriever import add_chunks, reset_collection

    wiki = []
    for p in sorted((FIXTURE / "wiki").glob("*.md")):
        wiki += chunk_markdown(p.read_text(encoding="utf-8"), f"wiki/{p.name}")
    sources = {
        "wiki": wiki,
        "dev_code": chunk_code_repo(FIXTURE / "shop_app"),
        "architecture": load_docs(FIXTURE / "architecture"),
        "automation_repo": chunk_code_repo(repo),
    }
    for name, chunks in sources.items():
        reset_collection(config.COLLECTIONS[name])
        add_chunks(config.COLLECTIONS[name], chunks)
        print(f"  indexed {name}: {len(chunks)} chunks")


def app_with_bug(bug: str | None) -> Path:
    """The shop as it is, or a copy with one file replaced by its buggy version from fixture/mutants/<bug>/."""
    if not bug:
        return FIXTURE / "shop_app"
    target = WORK / f"shop_app_{bug}"
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(FIXTURE / "shop_app", target)
    for f in (FIXTURE / "mutants" / bug).iterdir():
        shutil.copy(f, target / f.name)
    return target


def run_tests(python: str, repo: Path, files: list[str], junit: Path, mutant: str | None = None) -> dict:
    env = {"SHOP_APP_DIR": str(app_with_bug(mutant))}
    proc = run([python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={junit}", *files], repo, env)
    return {**count_tests(junit), "exit_code": proc.returncode, "tail": (proc.stdout + proc.stderr)[-1500:]}


BAD_OUTPUT = {}  # stage -> how many times the model's structured output was rejected as invalid JSON


def retrying(fn, what: str, tries: int = 6, bad_output_tries: int = 3):
    """Groq's free tier answers 429 / 413 when the per-minute token budget is used up: wait and try again.
    'tool_use_failed' means the model wrote invalid JSON for a structured output: the app would fail there, so
    each one is counted (BAD_OUTPUT) and the call is tried again, up to bad_output_tries times."""
    bad = 0
    for attempt in range(1, tries + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "tool_use_failed" in msg or "Failed to parse tool call" in msg:
                BAD_OUTPUT[what] = BAD_OUTPUT.get(what, 0) + 1
                bad += 1
                print(f"  {what}: the model's JSON was invalid ({bad}/{bad_output_tries})")
                if bad >= bad_output_tries:
                    raise
                continue
            if attempt == tries or not any(s in msg for s in ("429", "rate limit", "Rate limit", "413", "503")):
                raise
            print(f"  {what}: Groq busy ({msg[:80]}...), waiting 30 s")
            time.sleep(30)


# ---------------------------------------------------------------- judge
JUDGE_PROMPT = """You review functional test cases written by a QA engineer.

Acceptance criteria of the story:
{acs}

Test cases:
{cases}

For each acceptance criterion, decide whether at least one test case would actually verify it: its steps exercise
the behaviour and its expected result checks the specific outcome the criterion states (exact message, amount,
count or state). A case that only mentions the criterion in its traceability does not count.

Answer with JSON only, one key per criterion:
{{"AC-1": {{"covered": true, "by": ["TC-001"]}}, "AC-2": {{"covered": false, "by": []}}}}"""


def judge(story: dict, cases: list[dict]) -> dict[int, bool]:
    from langchain_groq import ChatGroq

    import config

    n = ac_count(story["acceptance_criteria"])
    acs = "\n".join(f"AC-{i}: {line.split('.', 1)[1].strip()}" for i, line in
                    enumerate(re.findall(r"(?m)^\s*\d+\..*$", story["acceptance_criteria"]), 1))
    text = "\n\n".join(f"{c['id']}: {c['title']}\nSteps:\n{c['steps']}\nExpected: {c['expected']}" for c in cases)
    llm = ChatGroq(model=JUDGE_MODEL, temperature=0, api_key=config.GROQ_API_KEY)
    answer = retrying(lambda: llm.invoke(JUDGE_PROMPT.format(acs=acs, cases=text)).content, "judge")
    return parse_judge(answer, n)


# ---------------------------------------------------------------- one story
def evaluate_story(key: str, python: str, repo: Path) -> dict:
    import config
    from agents.automation_agent import automation_agent
    from agents.spike_agent import spike_agent
    from agents.testcase_agent import testcase_agent

    story = json.loads((FIXTURE / "stories" / f"{key}.json").read_text(encoding="utf-8"))
    n = ac_count(story["acceptance_criteria"])
    state: dict = {"jira_key": key, "feature": story}
    timings = {}

    BAD_OUTPUT.clear()
    failed_stage = None
    for name, agent in (("spike", spike_agent), ("test_cases", testcase_agent), ("scripts", automation_agent)):
        started = time.time()
        try:
            state.update(retrying(lambda: agent(state), name))
        except Exception as e:  # noqa: BLE001
            # The stage failed even after retries: in the app the reviewer would have to run it again
            failed_stage = name
            print(f"  {key}: {name} FAILED: {str(e)[:120]}")
            break
        finally:
            timings[name] = round(time.time() - started, 1)
        print(f"  {key}: {name} done in {timings[name]} s")
    state.setdefault("spike", "")
    state.setdefault("test_cases", [])
    state.setdefault("scripts", [])
    state.setdefault("script_notes", "")
    state.setdefault("validation", "FAILED: not generated")

    cases = state["test_cases"]
    traced = set().union(*(ac_ids_in(c.get("traceability", "")) for c in cases)) if cases else set()
    judged = judge(story, cases) if cases else {i: False for i in range(1, n + 1)}
    mix = case_mix(cases)

    files = [f["path"] for f in state["scripts"] if f["path"].endswith(".py")]
    test_files = [p for p in files if Path(p).name.startswith("test_")]
    validation_ok = state["validation"].startswith("PASSED")
    out_dir = WORK / "outputs" / key
    out_dir.mkdir(parents=True, exist_ok=True)
    real = run_tests(python, repo, test_files, out_dir / "junit_real.xml") if test_files else count_tests(Path("-"))
    bug = run_tests(python, repo, test_files, out_dir / "junit_bug.xml", STORIES[key]) if test_files else count_tests(Path("-"))
    # A planted bug counts as caught when more tests fail with it than without it
    caught = bool(test_files) and (bug["failed"] + bug["errors"]) > (real["failed"] + real["errors"])

    # Keep the generated files on a branch of their own, so the next story starts from a clean tree
    run(["git", "add", "-A"], repo)
    run(["git", "-c", "user.name=eval", "-c", "user.email=eval@example.invalid", "commit", "-q", "-m", key], repo)
    (out_dir / "state.json").write_text(json.dumps({k: state[k] for k in ("spike", "test_cases", "scripts",
                                                                           "script_notes", "validation")}, indent=2),
                                        encoding="utf-8")
    return {
        "story": key,
        "failed_stage": failed_stage,
        "acceptance_criteria": n,
        "spike_lists_all_acs": all(i in ac_ids_in(state["spike"]) for i in range(1, n + 1)),
        "test_cases": len(cases),
        "case_mix": mix,
        "has_negative_and_edge": mix["negative"] > 0 and mix["edge"] > 0,
        "acs_traced": sum(i in traced for i in range(1, n + 1)),
        "acs_covered_by_judge": sum(judged.values()),
        "uncovered_by_judge": [f"AC-{i}" for i, ok in judged.items() if not ok],
        "script_files": len(files),
        "compiles_and_collects": validation_ok,
        "tests_generated": real["tests"],
        "tests_passed_on_correct_app": real["passed"],
        "planted_bug": STORIES[key],
        "tests_failed_with_bug": bug["failed"] + bug["errors"],
        "bug_caught": caught,
        "invalid_json_outputs": dict(BAD_OUTPUT),
        "seconds": timings,
        "model": config.GROQ_MODEL,
    }


def summarise(stories: list[dict]) -> dict:
    acs = sum(s["acceptance_criteria"] for s in stories)
    tests = sum(s["tests_generated"] for s in stories)
    return {
        "stories": len(stories),
        "acceptance_criteria": acs,
        "spikes_listing_every_ac": sum(s["spike_lists_all_acs"] for s in stories),
        "ac_traceability": round(sum(s["acs_traced"] for s in stories) / acs, 3),
        "ac_coverage_by_judge": round(sum(s["acs_covered_by_judge"] for s in stories) / acs, 3),
        "stories_with_negative_and_edge_cases": sum(s["has_negative_and_edge"] for s in stories),
        "test_cases": sum(s["test_cases"] for s in stories),
        "script_bundles_compiling_and_collecting": sum(s["compiles_and_collects"] for s in stories),
        "tests_generated": tests,
        "test_pass_rate_on_correct_app": round(sum(s["tests_passed_on_correct_app"] for s in stories) / tests, 3) if tests else 0.0,
        "planted_bugs_caught": sum(s["bug_caught"] for s in stories),
        # 3 calls per story (spike, test cases, scripts); test cases and scripts use structured output
        "invalid_json_outputs": sum(sum(s["invalid_json_outputs"].values()) for s in stories),
        "stories_with_a_failed_stage": sum(bool(s["failed_stage"]) for s in stories),
        "minutes_per_story": round(sum(sum(s["seconds"].values()) for s in stories) / len(stories) / 60, 1),
    }


def check_fixture(python: str, repo: Path) -> dict:
    """The hand-written reference tests: all pass on the real shop, and each planted bug fails at least one."""
    shutil.copy(FIXTURE / "reference_tests" / "test_reference.py", repo / "tests" / "test_reference.py")
    files = ["tests/test_reference.py"]
    real = run_tests(python, repo, files, WORK / "junit_reference.xml")
    caught = {bug: run_tests(python, repo, files, WORK / f"junit_reference_{bug}.xml", bug)["failed"] > 0
              for bug in STORIES.values()}
    (repo / "tests" / "test_reference.py").unlink()
    print(f"  reference tests: {real['passed']}/{real['tests']} pass on the real shop; bugs caught: {caught}")
    return {"tests": real["tests"], "passed": real["passed"], "bugs_caught": caught}


def rescore() -> None:
    """Re-run the text checks on the saved drafts (after a change to the checks); judge and test results are kept."""
    results = json.loads(RESULTS.read_text(encoding="utf-8"))
    for s in results["stories"]:
        saved = WORK / "outputs" / s["story"] / "state.json"
        if not saved.exists():
            continue
        state = json.loads(saved.read_text(encoding="utf-8"))
        n = s["acceptance_criteria"]
        traced = set().union(*(ac_ids_in(c.get("traceability", "")) for c in state["test_cases"])) if state["test_cases"] else set()
        s["spike_lists_all_acs"] = all(i in ac_ids_in(state["spike"]) for i in range(1, n + 1))
        s["acs_traced"] = sum(i in traced for i in range(1, n + 1))
    results["summary"] = summarise(results["stories"])
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["summary"], indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--automation-python", help="Python with pytest-playwright for the generated tests")
    parser.add_argument("--stories", nargs="*", default=list(STORIES), choices=list(STORIES))
    parser.add_argument("--check-fixture", action="store_true", help="only run the hand-written reference tests")
    parser.add_argument("--rescore", action="store_true", help="re-apply the checks to saved outputs, no LLM calls")
    args = parser.parse_args()
    if args.rescore:
        return rescore()
    if not args.automation_python:
        parser.error("--automation-python is required")
    os.environ["AUTOMATION_PYTHON"] = args.automation_python

    import config
    config.OUTPUTS_DIR = WORK / "outputs"  # agents save their drafts here instead of outputs/
    if not config.GROQ_API_KEY and not args.check_fixture:
        raise SystemExit("GROQ_API_KEY is not set (see .env.example)")

    WORK.mkdir(exist_ok=True)
    repo = fresh_automation_repo()
    fixture = check_fixture(args.automation_python, repo)
    if args.check_fixture:
        return
    if fixture["passed"] != fixture["tests"] or not all(fixture["bugs_caught"].values()):
        raise SystemExit("the fixture is broken: fix eval/fixture before trusting any result")

    print("building the index")
    build_index(repo)
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    by_story = {s["story"]: s for s in results.get("stories", [])}
    for key in args.stories:
        print(f"== {key}")
        by_story[key] = evaluate_story(key, args.automation_python, repo)
        print("  " + json.dumps({k: v for k, v in by_story[key].items() if k not in ("seconds", "case_mix")}))
    stories = [by_story[k] for k in STORIES if k in by_story]
    results = {"pipeline_model": PIPELINE_MODEL, "judge_model": JUDGE_MODEL, "reference_tests": fixture,
               "summary": summarise(stories), "stories": stories}
    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(results["summary"], indent=2))


if __name__ == "__main__":
    main()
