r"""Collects the evidence for a release decision and applies the gates (release/readiness.py).

    .venv\Scripts\python scripts\collect_release_evidence.py --version 1.1.0
        -> reports\release\1.1.0\evidence.json, decision.json (the gates), and the snapshot below
        -> prints the gates and the answer-key verdict (GO / NO-GO)

Everything here is deterministic: no LLM is called. What it collects:
    tests     runs the fast suites (test_mcp_server over stdio, and over HTTP when the mcp container is
              up; test_analytics without --llm). --full adds test_review_queue (one real review, LLM cost).
              Slow suites are never run here: run_samples.py takes 15-25 minutes and much of Groq's daily
              budget, so its stored result (eval_runs) is read instead, and flagged when it's stale.
    eval      the latest eval_runs row, a comparable baseline (the previous GO release's evaluation, else
              reports/stage1_baseline.json if it used the same samples), and the last change to the files
              that can change verdicts (EVAL_SENSITIVE)
    security  pip check; pip-audit (isolated, through uv, over this venv's pinned packages);
              a secrets scan of the project files; the MCP security checks from the HTTP test
    feedback  thumbs-down analyses: proposed and overdue, approved without a Jira ticket
    docs      README / WALKTHROUGH / TESTING not touched since the last code change

It also SNAPSHOTS the release, so a later release can be compared with it (the project has no git, and
run_samples overwrites its report every time):
    eval_detail.json      the per-check evaluation results (copy of reports/run_samples_<backend>.json)
    code/                 copies of the verdict-affecting files (EVAL_SENSITIVE)
    regression_case.json  what changed against the baseline (release/regression.py): checks that flipped,
                          with the passages retrieved now and before, and the code diffs. The investigation
                          crew (regression_crew/) starts from this file when the evaluation got worse.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from release.readiness import THRESHOLDS, evaluate, report  # noqa: E402
from release.regression import build_case, code_diffs  # noqa: E402

RELEASES = ROOT / "reports" / "release"
# pip-audit runs in its own throwaway environment through uv (which comes with the crew's venv): installed into
# either venv it would clash with their pinned packages (it needs a newer tomli than CrewAI allows)
UV = ROOT / "regression_crew" / ".venv" / "Scripts" / "uv.exe"
PIP_AUDIT = "pip-audit==2.10.1"
# Files whose change can change verdicts or retrieval: after editing one, the evaluation must be rerun
EVAL_SENSITIVE = ["agent/nodes.py", "agent/graph.py", "agent/state.py", "agent/memory.py", "agent/llm.py",
                  "components/chunker.py", "components/document_loader.py", "components/embeddings.py", "components/vision.py",
                  "components/vector_store.py", "components/catalog.py", "data/prechecks.yaml", "config.py"]
CODE_DIRS = ["agent", "components", "storage", "mcp_server", "pages", "release", "scripts", "app.py", "config.py"]
DOCS = ["README.md", "WALKTHROUGH.md", "TESTING.md"]
SKIP_DIRS = {".venv", "__pycache__", "secrets", "reports", "uploads", "models", "samples", "index", ".pytest_cache",
             "node_modules", "finetune"}
SCAN_SUFFIXES = {".py", ".md", ".json", ".yml", ".yaml", ".toml", ".txt", ".ps1", ".sh", ".ini", ".cfg", ".example", ".sql"}
SECRET_PATTERNS = {  # what a leaked credential looks like; .env and secrets/ are skipped (that's where they belong)
    "Groq API key": r"gsk_[A-Za-z0-9]{20,}",
    "OpenAI-style key": r"\bsk-(?!lf-)[A-Za-z0-9]{32,}",
    "Langfuse secret key": r"sk-lf-[0-9a-f-]{20,}",
    "Atlassian API token": r"ATATT[A-Za-z0-9_\-=]{30,}",
    "AWS access key": r"AKIA[0-9A-Z]{16}",
    "Private key": r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    "JWT": r"eyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{20,}",
}


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(timespec="seconds")


def run(cmd: list[str], timeout: int = 900) -> tuple[int, str]:
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env={**__import__("os").environ, "PYTHONIOENCODING": "utf-8"})
    return proc.returncode, proc.stdout + proc.stderr


def suite(name: str, cmd: list[str]) -> dict:
    """Runs one test script and reads its PASS / FAIL lines."""
    print(f"  running {name} ...", flush=True)
    code, out = run(cmd)
    lines = out.splitlines()
    failed = [ln[4:].strip().split("  (")[0] for ln in lines if ln.startswith("FAIL ")]
    return {"name": name, "passed": sum(ln.startswith("PASS ") for ln in lines), "failed": len(failed),
            "failed_checks": failed, "exit_code": code}


def mcp_container_up() -> bool:
    code, out = run(["docker", "inspect", "-f", "{{.State.Health.Status}}", "pci_precheck_mcp"], timeout=30)
    return code == 0 and out.strip() == "healthy"


def collect_tests(full: bool) -> tuple[dict, dict]:
    py = sys.executable
    suites = [suite("test_mcp_server (stdio)", [py, "scripts/test_mcp_server.py"]),
              suite("test_analytics", [py, "scripts/test_analytics.py"])]
    mcp_auth = {"ran": False}
    if mcp_container_up():
        http = suite("test_mcp_server (HTTP)", [py, "scripts/test_mcp_server.py", "--url", "http://localhost:8765/mcp"])
        suites.append(http)
        mcp_auth = {"ran": True, "passed": http["passed"], "failed": http["failed"], "failed_checks": http["failed_checks"]}
    else:
        suites.append({"name": "test_mcp_server (HTTP)", "skipped": True, "passed": 0, "failed": 0,
                       "note": "mcp container not running"})
    if full:
        suites.append(suite("test_review_queue", [py, "scripts/test_review_queue.py"]))
    return {"suites": suites}, mcp_auth


def last_change(paths: list[str]) -> tuple[str | None, str | None]:
    """The newest modification among these files/folders: (time, file)."""
    newest, which = 0.0, None
    for p in paths:
        target = ROOT / p
        files = [target] if target.is_file() else [f for f in target.rglob("*") if f.is_file()
                                                     and not SKIP_DIRS & set(f.relative_to(ROOT).parts)]
        for f in files:
            if f.suffix in (".pyc",):
                continue
            if f.stat().st_mtime > newest:
                newest, which = f.stat().st_mtime, f.relative_to(ROOT).as_posix()
    return (iso(newest), which) if which else (None, None)


def previous_go_release(version: str) -> dict | None:
    """The newest earlier release the crew and the answer key called GO: its evidence is the baseline."""
    best = None
    for decision in RELEASES.glob("*/decision.json"):
        if decision.parent.name == version:
            continue
        d = json.loads(decision.read_text(encoding="utf-8"))
        evidence = decision.parent / "evidence.json"
        if d.get("answer_key_verdict") == "GO" and evidence.exists():
            e = json.loads(evidence.read_text(encoding="utf-8"))
            if best is None or e["collected_at"] > best["collected_at"]:
                best = e
    return best


def evaluates_shipped_setup(row: dict) -> bool:
    """Is this eval_runs row an evaluation of what ships: a full run of the main sample set with the default
    embedding backend, search type and LLM? Runs of other setups, of the hard set or of a few samples are
    experiments: they stay in the history but never count as the release's evaluation.
    (Rows from before llm_model was recorded have no model: they were made with the default.)"""
    from config import DEFAULT_EMBED_BACKEND, DEFAULT_LLM_MODEL, DEFAULT_RETRIEVAL_SEARCH_TYPE, SMALL_LLM_MODEL
    return ((row.get("sample_set") or "main") == "main" and not row.get("subset")
            and row.get("embed_backend") == DEFAULT_EMBED_BACKEND
            and row.get("search_type") == DEFAULT_RETRIEVAL_SEARCH_TYPE
            and (row.get("llm_model") or DEFAULT_LLM_MODEL) == DEFAULT_LLM_MODEL
            # Since 2026-12-17 classification and the table mapping run on 20B: a run made with them on 120B
            # is not the shipped setup (rows without these fields are treated as the default, like llm_model)
            and (row.get("table_map_model") or SMALL_LLM_MODEL) == SMALL_LLM_MODEL
            and (row.get("classify_model") or SMALL_LLM_MODEL) == SMALL_LLM_MODEL
            # The model run by Groq, called directly or through OpenRouter pinned to Groq (config.LLM_PROVIDER); the
            # same open model on another host is another setup. Rows from before this was recorded: Groq.
            and (row.get("llm_host") or "groq") == "groq")


def collect_eval(version: str) -> dict:
    from storage import pg_records as records
    # The model is a column since the hard set came in; before that it was only in totals.run
    rows = records._execute("""SELECT run_at, embed_backend, search_type, subset, sample_set,
                                      COALESCE(llm_model, totals->'run'->>'llm_model') AS llm_model,
                                      totals->'run'->>'table_map_model' AS table_map_model,
                                      totals->'run'->>'classify_model' AS classify_model,
                                      totals->'run'->>'llm_host' AS llm_host, documents,
                                      (totals->>'false_passes')::int AS false_passes,
                                      checks, doc_type_accuracy, verdict_agreement, retrieval_hit_rate
                               FROM eval_runs ORDER BY run_at DESC LIMIT 50""")
    rows = [{**r, "run_at": r["run_at"].isoformat(timespec="seconds")} for r in rows]
    history = rows[:5]
    latest = next((r for r in rows if evaluates_shipped_setup(r)), None)
    prev = previous_go_release(version)
    if prev and prev["eval"].get("latest"):
        baseline = {**prev["eval"]["latest"], "source": f"release {prev['version']}"}
    else:
        stage1 = json.loads((ROOT / "reports" / "stage1_baseline.json").read_text(encoding="utf-8"))
        tot = stage1["totals"]
        baseline = {"run_at": stage1["run_at"], "checks": tot["checks"], "documents": tot["documents"],
                    "verdict_agreement": tot["verdict_agreement"], "retrieval_hit_rate": tot["retrieval_hit_rate"],
                    "doc_type_accuracy": tot["doc_type_accuracy"], "source": "reports/stage1_baseline.json"}
    when, which = last_change(EVAL_SENSITIVE)
    return {"latest": latest, "history": history, "baseline": baseline,
            "last_code_change": when, "last_code_change_file": which}


def pip_audit() -> dict:
    """pip-audit over this venv's exact versions (a pinned list, so nothing is resolved or installed)."""
    if not UV.exists():
        return {"ran": False, "note": "regression_crew venv not installed (it provides uv)"}
    code, frozen = run([sys.executable, "-m", "pip", "freeze", "--exclude-editable"], timeout=120)
    pins = "\n".join(ln for ln in frozen.splitlines() if "==" in ln)
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
        f.write(pins)
    print("  running pip-audit ...", flush=True)
    code, out = run([str(UV), "tool", "run", "--from", PIP_AUDIT, "pip-audit", "-r", f.name, "--no-deps", "--disable-pip",
                     "--format", "json", "--progress-spinner", "off"], timeout=600)
    Path(f.name).unlink(missing_ok=True)
    start = out.find("{")
    if start < 0:
        return {"ran": False, "note": out.strip().splitlines()[-1][:200] if out.strip() else "no output"}
    data = json.loads(out[start:out.rfind("}") + 1])
    merged = {}  # pip-audit can list one advisory twice (one entry per fixed release line): merge them
    for d in data.get("dependencies", []):
        for v in d.get("vulns", []):
            key = (d["name"], v["id"])
            entry = merged.setdefault(key, {"package": d["name"], "version": d["version"], "id": v["id"],
                                            "aliases": v.get("aliases", []), "fix_versions": [],
                                            "description": (v.get("description") or "")[:300]})
            entry["fix_versions"] = sorted(set(entry["fix_versions"]) | set(v.get("fix_versions", [])))
    vulns = list(merged.values())
    return {"ran": True, "packages": len(data.get("dependencies", [])), "vulnerabilities": vulns}


def secrets_scan() -> list[dict]:
    found = []
    for f in ROOT.rglob("*"):
        rel = f.relative_to(ROOT)
        if not f.is_file() or SKIP_DIRS & set(rel.parts) or f.name == ".env" or f.stat().st_size > 1_000_000:
            continue
        if f.suffix not in SCAN_SUFFIXES and f.name not in (".mcp.json", ".env.example"):
            continue
        for n, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for kind, pattern in SECRET_PATTERNS.items():
                if re.search(pattern, line):
                    found.append({"file": rel.as_posix(), "line": n, "kind": kind})
    return found


def baseline_snapshot(version: str) -> tuple[Path | None, dict, str]:
    """(code snapshot dir or None, per-check detail, label) of the baseline: the previous GO release's
    snapshot, else reports/stage1_baseline.json (per-check detail, but no code snapshot)."""
    best = None
    for decision in RELEASES.glob("*/decision.json"):
        rel = decision.parent
        if rel.name != version and (rel / "eval_detail.json").exists():
            d = json.loads(decision.read_text(encoding="utf-8"))
            if d.get("answer_key_verdict") == "GO" and (best is None or rel.stat().st_mtime > best.stat().st_mtime):
                best = rel
    if best:
        return best / "code", json.loads((best / "eval_detail.json").read_text(encoding="utf-8")), f"release {best.name}"
    stage1 = ROOT / "reports" / "stage1_baseline.json"
    return None, json.loads(stage1.read_text(encoding="utf-8")), "reports/stage1_baseline.json"


def retrieved_passages(detail: dict) -> dict:
    """{(sample, precheck_id): passages the agent was given} from the runs table, by each sample's thread."""
    from storage import pg_records as records
    ids = {s["thread_id"]: name for name, s in detail.get("samples", {}).items() if s.get("thread_id")}
    if not ids:
        return {}
    rows = records._execute("SELECT thread_id, results FROM runs WHERE thread_id = ANY(%s)", (list(ids),))
    return {(ids[r["thread_id"]], c["precheck_id"]): c.get("retrieved", [])
            for r in rows for c in (r["results"] or [])}


def snapshot_and_case(version: str, out_dir: Path) -> dict | None:
    """Copies this release's evaluation detail and verdict-affecting code, and builds the regression case."""
    from config import EMBED_BACKEND
    detail_file = ROOT / "reports" / f"run_samples_{EMBED_BACKEND}.json"  # the full run (not _subset)
    if not detail_file.exists():
        print("  [no per-check evaluation detail yet: run scripts/run_samples.py]")
        return None
    shutil.copy(detail_file, out_dir / "eval_detail.json")
    code_dir = out_dir / "code"
    shutil.rmtree(code_dir, ignore_errors=True)
    for rel in EVAL_SENSITIVE:
        if (ROOT / rel).is_file():
            (code_dir / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, code_dir / rel)
    current = json.loads(detail_file.read_text(encoding="utf-8"))
    base_code, baseline, label = baseline_snapshot(version)
    case = build_case(current, baseline, json.loads((ROOT / "samples" / "expected.json").read_text(encoding="utf-8")),
                      current_label=f"release {version} (evaluation {current['run_at']})",
                      baseline_label=f"{label} (evaluation {baseline.get('run_at')})",
                      retrieved_now=retrieved_passages(current), retrieved_before=retrieved_passages(baseline),
                      diffs=code_diffs(code_dir, base_code))
    (out_dir / "regression_case.json").write_text(json.dumps(case, indent=2, default=str), encoding="utf-8")
    return case


def collect_feedback() -> dict:
    from storage import pg_records as records
    rows = records._execute("SELECT id, status, fix_type, analysed_for, jira_key FROM thumbs_down_analyses")
    cutoff = date.today() - timedelta(days=THRESHOLDS["feedback_max_age_days"])
    proposed = [r for r in rows if r["status"] == "proposed"]
    return {"proposed": len(proposed),
            # a count, named so nobody (person or LLM) reads it as a number of days
            "overdue_proposed": sum(r["analysed_for"] < cutoff for r in proposed),
            "overdue_after_days": THRESHOLDS["feedback_max_age_days"],
            "approved": sum(r["status"] == "approved" for r in rows),
            "rejected": sum(r["status"] == "rejected" for r in rows),
            "approved_without_ticket": [r["id"] for r in rows if r["status"] == "approved"
                                        and r["fix_type"] != "no_action" and not r["jira_key"]],
            "approved_with_ticket": [{"id": r["id"], "jira_key": r["jira_key"]} for r in rows if r["jira_key"]]}


def collect_docs() -> dict:
    when, which = last_change(CODE_DIRS)
    files = {d: iso((ROOT / d).stat().st_mtime) for d in DOCS if (ROOT / d).exists()}
    return {"files": files, "last_code_change": when, "last_code_change_file": which,
            "stale": [d for d, t in files.items() if when and t < when]}


def changed_files(since: str | None) -> list[str]:
    if not since:
        return []
    out = []
    for p in CODE_DIRS + DOCS + ["requirements.txt", "docker-compose.yml"]:
        target = ROOT / p
        files = [target] if target.is_file() else [f for f in target.rglob("*") if f.is_file()
                                                     and not SKIP_DIRS & set(f.relative_to(ROOT).parts)]
        out += [f.relative_to(ROOT).as_posix() for f in files if f.suffix != ".pyc" and iso(f.stat().st_mtime) > since]
    return sorted(set(out))


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Collect release evidence and apply the gates")
    parser.add_argument("--version", required=True, help="the version being released, e.g. 1.1.0")
    parser.add_argument("--full", action="store_true", help="also run test_review_queue (one real review)")
    args = parser.parse_args()

    print(f"Collecting evidence for {args.version}")
    tests, mcp_auth = collect_tests(args.full)
    ev = collect_eval(args.version)
    prev = previous_go_release(args.version)
    evidence = {
        "version": args.version,
        "collected_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tests": tests,
        "eval": ev,
        "security": {"pip_check": (lambda r: {"ok": r[0] == 0, "output": r[1].strip()[:1000]})(
                         run([sys.executable, "-m", "pip", "check"], timeout=120)),
                     "pip_audit": pip_audit(), "secrets": secrets_scan(), "mcp_auth": mcp_auth},
        "feedback": collect_feedback(),
        "docs": collect_docs(),
        "previous_release": prev["version"] if prev else None,
        "changed_files": changed_files(prev["collected_at"] if prev else (ev["latest"] or {}).get("run_at")),
    }
    out_dir = RELEASES / args.version
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "evidence.json").write_text(json.dumps(evidence, indent=2, default=str), encoding="utf-8")
    print(f"\nEvidence: {out_dir / 'evidence.json'}")
    case = snapshot_and_case(args.version, out_dir)
    if case:
        print(f"Snapshot: eval_detail.json + code/. Against {case['baseline']}: {len(case['regressions'])} "
              f"regression(s), {len(case['fixes'])} fix(es) on {case['compared']['shared_checks']} shared checks "
              f"-> {out_dir / 'regression_case.json'}")
    print()
    result = evaluate(evidence)
    # The official decision, recorded so the next release can find its baseline (the newest GO release)
    (out_dir / "decision.json").write_text(json.dumps({"version": args.version, "answer_key_verdict": result["verdict"],
                                                       "decided_at": evidence["collected_at"], **result}, indent=2),
                                           encoding="utf-8")
    print(report(result))


if __name__ == "__main__":
    main()
