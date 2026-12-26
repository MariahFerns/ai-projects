"""Release readiness: the ANSWER KEY. Turns an evidence bundle into gates and a GO / NO-GO verdict.

    evidence.json (scripts/collect_release_evidence.py, or a seeded scenario in release/scenarios/)
        -> evaluate(evidence) -> {"verdict": "GO" | "NO-GO", "gates": [{id, status, title, detail}, ...]}

Pass/fail rules are decided HERE, in code: free, instant and the same every time. (An LLM crew that
re-checked these gates was tried and dropped: ~40k tokens to reach, at best, the same answer.) When an
evaluation gate fails, the investigation crew (regression_crew/) works out WHY, starting from
release/regression.py's case.

Standard library only, so both the project venv and the crew's own venv can import it.
Every threshold is in THRESHOLDS below.
"""

THRESHOLDS = {
    "verdict_floor": 0.85,        # verdict agreement must never be below this, baseline or not
    "max_drop": 0.02,             # ...nor more than 2 points below a comparable baseline
    "retrieval_max_drop": 0.02,   # retrieval hit rate: at most 2 points below a comparable baseline
    "doc_type_accuracy": 1.0,     # every sample classified as the right document type
    "feedback_max_age_days": 7,   # proposed thumbs-down analyses older than this: warning
}
EPS = 1e-9  # 0.899999999 vs 0.9: float noise must not flip a gate

# Gate ids, in the order a release manager would read them. "fail" blocks the release, "warn" doesn't.
GATES = {
    "tests_pass": "All automated test suites pass",
    "eval_fresh": "Evaluation is a full run, newer than the last change to verdict-affecting code",
    "eval_verdict": "Verdict agreement within limits",
    "eval_false_pass": "No check passed that the answer key fails",
    "eval_retrieval": "Retrieval hit rate within limits",
    "eval_doc_type": "Every sample classified as the right document type",
    "deps_consistent": "Installed packages are consistent (pip check)",
    "vulns_fixable": "No dependency vulnerability that already has a fix",
    "no_secrets": "No secrets in the project files",
    "mcp_auth": "Remote MCP server security checks pass",
    "docs_updated": "Docs updated after the last code change",
    "feedback_triaged": "Thumbs-down analyses reviewed in time",
    "fixes_ticketed": "Approved fixes have a Jira ticket",
}


def is_false_pass(check: dict) -> bool:
    """One scored check of a run_samples report: the agent said pass where the answer key says fail or
    insufficient. The one wrong answer that lets a gap reach the assessor unflagged (a wrong fail only costs a
    second look), so eval_false_pass allows none. scripts/run_samples.py counts them into the run's totals."""
    expected = check["expected"] if isinstance(check["expected"], list) else [check["expected"]]
    return check.get("got") == "pass" and "pass" not in expected


def _gate(gate_id: str, status: str, detail: str) -> dict:
    return {"id": gate_id, "status": status, "title": GATES[gate_id], "detail": detail}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def comparable_baseline(evidence: dict) -> dict | None:
    """The baseline to compare with: only if it was measured on the same sample set (same number of
    checks). Comparing 40/45 with 34/37 would mix two different tests."""
    latest, baseline = evidence["eval"].get("latest"), evidence["eval"].get("baseline")
    if latest and baseline and baseline.get("checks") == latest.get("checks"):
        return baseline
    return None


def evaluate(evidence: dict) -> dict:
    t = THRESHOLDS
    gates = []

    # ---------- tests ----------
    suites = evidence["tests"]["suites"]
    ran = [s for s in suites if not s.get("skipped")]
    failing = [s for s in ran if s["failed"] or s.get("exit_code", 0) != 0]
    if not ran:
        gates.append(_gate("tests_pass", "fail", "No test suite ran."))
    elif failing:
        gates.append(_gate("tests_pass", "fail", "; ".join(
            f"{s['name']}: {s['failed']} failed ({', '.join(s.get('failed_checks', [])[:3]) or 'exit code ' + str(s.get('exit_code'))})"
            for s in failing)))
    else:
        gates.append(_gate("tests_pass", "pass", ", ".join(f"{s['name']} {s['passed']}/{s['passed']}" for s in ran)))

    # ---------- evaluation ----------
    ev = evidence["eval"]
    latest, base = ev.get("latest"), comparable_baseline(evidence)
    if not latest:
        gates.append(_gate("eval_fresh", "fail", "No evaluation run recorded: run scripts/run_samples.py."))
    elif latest.get("subset"):
        gates.append(_gate("eval_fresh", "fail", "The latest evaluation ran only some samples (subset): run all of them."))
    elif ev.get("last_code_change") and latest["run_at"] < ev["last_code_change"]:
        gates.append(_gate("eval_fresh", "fail",
                           f"Evaluation from {latest['run_at'][:16]} is older than the last change to "
                           f"{ev.get('last_code_change_file')} ({ev['last_code_change'][:16]}): run scripts/run_samples.py."))
    else:
        gates.append(_gate("eval_fresh", "pass", f"Full run on {latest['run_at'][:16]}, after the last code change."))

    if latest:
        va = latest["verdict_agreement"]
        need = max(t["verdict_floor"], base["verdict_agreement"] - t["max_drop"]) if base else t["verdict_floor"]
        against = f"baseline {_pct(base['verdict_agreement'])} - 2 pts" if base else "the floor (no comparable baseline)"
        gates.append(_gate("eval_verdict", "pass" if va + EPS >= need else "fail",
                           f"{_pct(va)} on {latest['checks']} checks; needs {_pct(need)} ({against})."))
        # Zero tolerance: a pass where the key says fail or insufficient lets a gap through unflagged.
        # Runs from before 2026-12-26 didn't count them; the gate is left out for those (eval_fresh asks for a
        # new run after any verdict-affecting change anyway, and that run counts them)
        if latest.get("false_passes") is not None:
            fp = latest["false_passes"]
            gates.append(_gate("eval_false_pass", "pass" if fp == 0 else "fail",
                               f"{fp} check(s) passed that the answer key fails or finds insufficient."
                               if fp else f"None of {latest['checks']} checks."))
        rh = latest["retrieval_hit_rate"]
        if base:
            need = base["retrieval_hit_rate"] - t["retrieval_max_drop"]
            gates.append(_gate("eval_retrieval", "pass" if rh + EPS >= need else "fail",
                               f"{_pct(rh)}; needs {_pct(need)} (baseline {_pct(base['retrieval_hit_rate'])} - 2 pts)."))
        else:
            gates.append(_gate("eval_retrieval", "warn",
                               f"{_pct(rh)}; no baseline on the same {latest['checks']} checks to compare with."))
        dt = latest["doc_type_accuracy"]
        gates.append(_gate("eval_doc_type", "pass" if dt + EPS >= t["doc_type_accuracy"] else "fail",
                           f"{_pct(dt)} of samples classified correctly."))
    else:
        for gid in ("eval_verdict", "eval_retrieval", "eval_doc_type"):
            gates.append(_gate(gid, "fail", "No evaluation to check."))

    # ---------- security ----------
    sec = evidence["security"]
    pc = sec["pip_check"]
    gates.append(_gate("deps_consistent", "pass" if pc["ok"] else "fail",
                       "No broken requirements." if pc["ok"] else pc.get("output", "pip check failed")[:200]))
    audit = sec["pip_audit"]
    fixable = [v for v in audit.get("vulnerabilities", []) if v.get("fix_versions")]
    unfixed = [v for v in audit.get("vulnerabilities", []) if not v.get("fix_versions")]
    if not audit.get("ran"):
        gates.append(_gate("vulns_fixable", "warn", "pip-audit didn't run: " + audit.get("note", "not installed")))
    elif fixable:
        gates.append(_gate("vulns_fixable", "fail", "; ".join(
            f"{v['package']} {v['version']}: {v['id']} (fixed in {', '.join(v['fix_versions'])})" for v in fixable)))
    elif unfixed:
        gates.append(_gate("vulns_fixable", "warn", "No fix released yet for: " + "; ".join(
            f"{v['package']} {v['version']}: {v['id']}" for v in unfixed)))
    else:
        gates.append(_gate("vulns_fixable", "pass", "No known vulnerabilities."))
    secrets = sec.get("secrets", [])
    gates.append(_gate("no_secrets", "fail" if secrets else "pass",
                       "; ".join(f"{s['kind']} in {s['file']}:{s['line']}" for s in secrets) or "None found."))
    mcp = sec.get("mcp_auth", {})
    if not mcp.get("ran"):
        gates.append(_gate("mcp_auth", "warn", "The remote MCP server wasn't tested (container not running)."))
    elif mcp.get("failed"):
        gates.append(_gate("mcp_auth", "fail", f"{mcp['failed']} failed: " + ", ".join(mcp.get("failed_checks", [])[:3])))
    else:
        gates.append(_gate("mcp_auth", "pass", f"{mcp.get('passed', 0)} checks passed (tokens, scopes, rate limits)."))

    # ---------- docs and feedback (warnings) ----------
    stale = evidence["docs"].get("stale", [])
    gates.append(_gate("docs_updated", "warn" if stale else "pass",
                       ("Not updated since the last code change: " + ", ".join(stale)) if stale else "Up to date."))
    fb = evidence["feedback"]
    old = fb.get("overdue_proposed", 0)
    gates.append(_gate("feedback_triaged", "warn" if old else "pass",
                       f"{old} proposed analysis(es) older than {t['feedback_max_age_days']} days." if old
                       else f"{fb.get('proposed', 0)} proposed, none overdue."))
    unticketed = fb.get("approved_without_ticket", [])
    gates.append(_gate("fixes_ticketed", "warn" if unticketed else "pass",
                       f"Approved without a ticket: analyses {', '.join(map(str, unticketed))}." if unticketed
                       else "Every approved fix has a ticket."))

    verdict = "NO-GO" if any(g["status"] == "fail" for g in gates) else "GO"
    return {"verdict": verdict, "gates": gates,
            "failing": [g["id"] for g in gates if g["status"] == "fail"],
            "warnings": [g["id"] for g in gates if g["status"] == "warn"]}


def report(result: dict) -> str:
    """The gates as plain text (the collector prints it; the crew's tool returns it)."""
    icon = {"pass": "PASS", "fail": "FAIL", "warn": "WARN"}
    lines = [f"Verdict: {result['verdict']}"]
    lines += [f"{icon[g['status']]}  {g['id']}: {g['title']}. {g['detail']}" for g in result["gates"]]
    return "\n".join(lines)
