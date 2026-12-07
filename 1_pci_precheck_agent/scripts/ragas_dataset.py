r"""Builds the RAGAS dataset from the latest full evaluation (step 1 of 2; no LLM calls).

    .venv\Scripts\python scripts\ragas_dataset.py
    ragas_eval\.venv\Scripts\python ragas_eval\evaluate.py          step 2: the scores (own venv, uses Groq)

One sample per evaluated precheck of reports/run_samples_<backend>.json:
    user_input          the precheck's question and pass criteria (data/prechecks.yaml)
    retrieved_contexts  the passages the agent was given (from the runs table, by the sample's thread_id)
    response            the agent's verdict and reason
    reference           the answer key: the expected verdict and the phrase the right passage contains
Writes reports/ragas_dataset_<backend>.json. Two steps because RAGAS has its own dependencies (own venv, like the
regression crew), while the passages are in Postgres, which only the project's venv reaches.
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

from config import BASE_DIR, EMBED_BACKEND, SAMPLES_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    report_file = BASE_DIR / "reports" / f"run_samples_{EMBED_BACKEND}.json"
    report = json.loads(report_file.read_text(encoding="utf-8"))
    expected = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))
    expected |= json.loads((SAMPLES_DIR / "packages.json").read_text(encoding="utf-8"))
    catalog = yaml.safe_load((BASE_DIR / "data" / "prechecks.yaml").read_text(encoding="utf-8"))
    checks = {c["id"]: c for c in catalog["common_checks"]} | {c["id"]: c for t in catalog["document_types"] for c in t["checks"]}

    rows, missing = [], 0
    for name, sample in report["samples"].items():
        run = records.get_run(sample["thread_id"]) or {}
        results = {r["precheck_id"]: r for r in run.get("results") or []}
        for check_id, outcome in sample["checks"].items():
            result = results.get(check_id)
            if not result:
                missing += 1
                continue
            key = expected[name]["checks"][check_id]
            check = checks[check_id]
            rows.append({
                "sample": name, "precheck_id": check_id,
                "user_input": f"{check['question']} Passes when: {check['pass_criteria']}",
                "retrieved_contexts": [p["text"] for p in result.get("retrieved", [])],
                "response": f"Verdict: {outcome['got']}. {outcome['reason']}",
                "reference": f"Verdict: {key['verdict']}. The deciding passage contains: \"{key['evidence_contains']}\".",
                "verdict_ok": outcome["verdict_ok"], "retrieval_hit": outcome["retrieval_hit"],
            })
    out = BASE_DIR / "reports" / f"ragas_dataset_{EMBED_BACKEND}.json"
    out.write_text(json.dumps({"source": report_file.name, "run_at": report["run_at"], "samples": rows}, indent=2,
                              ensure_ascii=False), encoding="utf-8")
    print(f"{len(rows)} samples from {report_file.name} (run {report['run_at']})"
          + (f"; {missing} skipped (their review's saved results are gone)" if missing else ""))
    print(f"Saved {out.relative_to(BASE_DIR)}")


if __name__ == "__main__":
    main()
