"""Builds an INVESTIGATION CASE from two evaluation runs: which checks flipped, with what to look at.

    case = build_case(current, baseline, expected, ...)    (pure code, no LLM)

When the release gate (readiness.py) fails on evaluation, someone has to find out WHY the agent got worse.
That starts with facts code can compute exactly, so the investigation crew (regression_crew/) doesn't
spend tokens rediscovering them:
    regressions   checks right in the baseline and wrong now (and fixes: wrong before, right now), compared
                  per (sample, precheck) on the samples BOTH runs evaluated, so runs over different sample
                  sets can still be compared on what they share
    per check     expected vs got, the agent's reason, whether retrieval hit, the phrase the right evidence
                  contains (samples/expected.json), and the passages retrieved now and in the baseline
    code_diffs    unified diffs of the verdict-affecting files between the two releases' snapshots

Standard library only: the crew's own venv imports it too.
"""

import difflib
import json
from pathlib import Path

PASSAGE_CHARS = 600  # passages are trimmed: enough to judge, not enough to blow the token budget


def _checks(detail: dict) -> dict:
    """{(sample, precheck_id): check} from a run_samples-style detail file."""
    return {(s, pid): {**c, "thread_id": sample.get("thread_id")}
            for s, sample in detail.get("samples", {}).items() for pid, c in sample.get("checks", {}).items()}


def code_diffs(current_code: Path | None, baseline_code: Path | None) -> dict:
    """{file: unified diff} for every snapshotted file that differs; {"_note": ...} if a snapshot is missing."""
    if not current_code or not baseline_code or not current_code.exists() or not baseline_code.exists():
        return {"_note": "not available: the baseline has no code snapshot (snapshots start with the first "
                         "release collected after this feature)"}
    diffs = {}
    files = {p.relative_to(current_code).as_posix() for p in current_code.rglob("*") if p.is_file()}
    files |= {p.relative_to(baseline_code).as_posix() for p in baseline_code.rglob("*") if p.is_file()}
    for rel in sorted(files):
        old = (baseline_code / rel).read_text(encoding="utf-8").splitlines() if (baseline_code / rel).exists() else []
        new = (current_code / rel).read_text(encoding="utf-8").splitlines() if (current_code / rel).exists() else []
        if old != new:
            diffs[rel] = "\n".join(difflib.unified_diff(old, new, f"baseline/{rel}", f"current/{rel}", n=2, lineterm=""))
    return diffs


def _trim(passages: list[dict] | None) -> list[dict]:
    return [{"rank": p.get("rank"), "location": p.get("location"), "text": (p.get("text") or "")[:PASSAGE_CHARS]}
            for p in (passages or [])]


def build_case(current: dict, baseline: dict, expected: dict, *, current_label: str, baseline_label: str,
               retrieved_now: dict | None = None, retrieved_before: dict | None = None,
               diffs: dict | None = None) -> dict:
    """current / baseline: run_samples detail files ({"run_at", "totals", "samples"}).
    expected: samples/expected.json (the answer key per sample: verdicts and evidence phrases).
    retrieved_now / retrieved_before: {(sample, precheck_id): [passages]} read from the runs table."""
    now, before = _checks(current), _checks(baseline)
    shared = sorted(set(now) & set(before))
    regressions, fixes = [], []
    for key in shared:
        sample, pid = key
        c, b = now[key], before[key]
        if b["verdict_ok"] and not c["verdict_ok"]:
            exp = expected.get(sample, {}).get("checks", {}).get(pid, {})
            regressions.append({
                "sample": sample, "precheck_id": pid, "thread_id": c["thread_id"],
                "expected": c["expected"], "got_before": b["got"], "got_now": c["got"],
                "reason_now": c.get("reason"), "reason_before": b.get("reason"),
                "retrieval_hit_now": c.get("retrieval_hit"), "retrieval_hit_before": b.get("retrieval_hit"),
                "evidence_should_contain": exp.get("evidence_contains"),
                "evidence_file": c.get("evidence_file") or sample,
                "retrieved_now": _trim((retrieved_now or {}).get(key)),
                "retrieved_before": _trim((retrieved_before or {}).get(key)),
            })
        elif not b["verdict_ok"] and c["verdict_ok"]:
            fixes.append({"sample": sample, "precheck_id": pid, "expected": c["expected"],
                          "got_before": b["got"], "got_now": c["got"]})
    only_now = sorted({s for s, _ in now} - {s for s, _ in before})
    return {
        "current": current_label, "baseline": baseline_label,
        "compared": {"shared_checks": len(shared), "samples_only_in_current": only_now,
                     "verdict_agreement_now": current.get("totals", {}).get("verdict_agreement"),
                     "verdict_agreement_before": baseline.get("totals", {}).get("verdict_agreement")},
        "regressions": regressions, "fixes": fixes,
        "still_wrong": [{"sample": s, "precheck_id": p} for (s, p) in shared
                        if not now[(s, p)]["verdict_ok"] and not before[(s, p)]["verdict_ok"]],
        "code_diffs": diffs if diffs is not None else {"_note": "not available"},
    }


def load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))
