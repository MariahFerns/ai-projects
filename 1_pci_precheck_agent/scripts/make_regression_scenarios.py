r"""Builds the seeded cases for the regression investigation crew (regression_crew/scenarios/*.json).

    .venv\Scripts\python scripts\make_regression_scenarios.py

Each case starts from REAL data: the latest full evaluation (reports/run_samples_<backend>.json), the passages
each check was really given (runs table), the review documents' real chunks (pgvector) and the real prompt
and config lines. Then ONE known cause is planted, so the crew's answer can be graded:

    prompt_rule          a prompt rule ("if any detail is unclear, answer insufficient") in agent/nodes.py:
                         3 passes become insufficient although the right passage was retrieved
                         -> wrong_judgement x3, culprit agent/nodes.py
    chunk_size           smaller chunks: the passage with the evidence is no longer retrieved, though it's
                         still in the document -> retrieval_miss x3, culprit config.py
    mixed_with_bad_key   DOC_TOP_K 3 -> 1 drops IRP-01's evidence (it was ranked 2nd) -> retrieval_miss,
                         culprit config.py; and an answer key that expects PT-03 to pass although the
                         report says segmentation testing was out of scope: the agent's "fail" is right
                         -> answer_key_wrong, culprit none
The "expected" block is the answer key; regression_crew/main.py hides it from the crew.
"""

import difflib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import EMBED_BACKEND  # noqa: E402
from release.regression import PASSAGE_CHARS  # noqa: E402
from storage import pg_records as records  # noqa: E402

OUT = ROOT / "regression_crew" / "scenarios"
DETAIL = json.loads((ROOT / "reports" / f"run_samples_{EMBED_BACKEND}.json").read_text(encoding="utf-8"))
EXPECTED = json.loads((ROOT / "samples" / "expected.json").read_text(encoding="utf-8"))


def thread(sample: str) -> str:
    return DETAIL["samples"][sample]["thread_id"]


def result(sample: str, pid: str) -> dict:
    rows = records._execute("SELECT results FROM runs WHERE thread_id = %s", (thread(sample),))
    return next(c for c in rows[0]["results"] if c["precheck_id"] == pid)


def chunks(sample: str) -> list[dict]:
    rows = records._execute("""SELECT e.document, e.cmetadata FROM langchain_pg_embedding e
                               JOIN langchain_pg_collection c ON c.uuid = e.collection_id
                               WHERE c.name = %s AND e.cmetadata->>'thread_id' = %s""",
                            (f"evidence_{EMBED_BACKEND}", thread(sample)))
    return [{"location": r["cmetadata"].get("location", sample), "text": r["document"][:PASSAGE_CHARS]} for r in rows]


def trim(passages: list[dict]) -> list[dict]:
    return [{"rank": p.get("rank"), "location": p.get("location"), "text": (p.get("text") or "")[:PASSAGE_CHARS]}
            for p in passages]


def regression(sample: str, pid: str, got_now: str, reason_now: str, retrieved_now: list[dict] | None = None,
               expected: str | None = None, phrase: str | None = None, got_before: str | None = None) -> dict:
    real = result(sample, pid)
    exp = EXPECTED[sample]["checks"][pid]
    return {"sample": sample, "precheck_id": pid, "thread_id": thread(sample),
            "expected": expected or exp["verdict"], "got_before": got_before or real["verdict"], "got_now": got_now,
            "reason_now": reason_now, "reason_before": real["reason"],
            "retrieval_hit_now": retrieved_now is None, "retrieval_hit_before": True,
            "evidence_should_contain": phrase or exp.get("evidence_contains"), "evidence_file": sample,
            "retrieved_now": trim(real["retrieved"] if retrieved_now is None else retrieved_now),
            "retrieved_before": trim(real["retrieved"])}


def without(sample: str, pid: str, phrase: str, keep: int) -> list[dict]:
    """The passages the agent would get if the one holding the evidence were no longer retrieved."""
    others = [c for c in chunks(sample) if phrase.lower() not in c["text"].lower()]
    real_others = [p for p in result(sample, pid)["retrieved"] if phrase.lower() not in p["text"].lower()]
    picked = (real_others + others)[:keep]
    return [{**p, "rank": i} for i, p in enumerate(picked, 1)]


def diff(file: str, old: list[str], new: list[str]) -> str:
    return "\n".join(difflib.unified_diff(old, new, f"baseline/{file}", f"current/{file}", n=1, lineterm=""))


def case(name: str, about: str, regs: list[dict], diffs: dict, expected: list[dict]) -> None:
    samples = {r["sample"] for r in regs}
    standard = {}  # the PCI DSS passages each check was given, for the search_pci_standard stand-in
    for r in regs:
        real = result(r["sample"], r["precheck_id"])
        if real.get("standard_refs"):
            standard[real.get("requirement", "")] = real["standard_refs"][0]["text"][:PASSAGE_CHARS]
    data = {"about": about, "current": f"scenario {name}", "baseline": "the previous release",
            "compared": {"shared_checks": 45, "samples_only_in_current": [],
                         "verdict_agreement_now": round((40 - len(regs)) / 45, 4), "verdict_agreement_before": round(40 / 45, 4)},
            "regressions": regs, "fixes": [], "still_wrong": [], "code_diffs": diffs,
            "document_chunks": {thread(s): chunks(s) for s in samples}, "standard": standard, "expected": expected}
    (OUT / f"{name}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{name}: {len(regs)} regressions, {sum(len(v) for v in data['document_chunks'].values())} document chunks")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    OUT.mkdir(parents=True, exist_ok=True)
    nodes = (ROOT / "agent" / "nodes.py").read_text(encoding="utf-8").splitlines()
    anchor = next(i for i, ln in enumerate(nodes) if "Judge ONLY from the document excerpts below" in ln)
    old = nodes[anchor - 1:anchor + 2]
    new = old[:2] + ['        "If any detail is unclear or not stated word for word, answer insufficient. "'] + old[2:]
    prompt_diff = {"agent/nodes.py": diff("agent/nodes.py", old, new)}

    case("prompt_rule",
         "A stricter prompt rule makes the agent answer insufficient whenever anything isn't stated word for word.",
         [regression("isp_clean.docx", "GEN-APPROVAL", "insufficient",
                     "An approver is named, but the excerpt doesn't state the approval date word for word, so the approval can't be fully confirmed."),
          regression("irp_clean.pdf", "IRP-01", "insufficient",
                     "Roles are listed, but it isn't stated word for word that each role's contact details are kept current."),
          regression("pentest_report.pdf", "PT-01", "insufficient",
                     "Testing dates in June 2026 appear, but the report doesn't state word for word that both internal and external tests were completed.")],
         prompt_diff,
         [{"sample": "isp_clean.docx", "precheck_id": "GEN-APPROVAL", "cause": "wrong_judgement", "culprit_file": "agent/nodes.py"},
          {"sample": "irp_clean.pdf", "precheck_id": "IRP-01", "cause": "wrong_judgement", "culprit_file": "agent/nodes.py"},
          {"sample": "pentest_report.pdf", "precheck_id": "PT-01", "cause": "wrong_judgement", "culprit_file": "agent/nodes.py"}])

    config_diff = diff("config.py", ["MAX_CHUNK_TOKENS = 256  # Docling HybridChunker limit, counted with the embedding model's tokenizer",
                                     "DOC_TOP_K = 3  # document chunks given to the LLM per precheck"],
                       ["MAX_CHUNK_TOKENS = 96  # Docling HybridChunker limit, counted with the embedding model's tokenizer",
                        "DOC_TOP_K = 2  # document chunks given to the LLM per precheck"])
    picks = [("isp_clean.docx", "ISP-02", "insufficient", "The excerpts describe the policy's scope and roles but say nothing about how often it is reviewed."),
             ("irp_clean.pdf", "IRP-02", "insufficient", "The excerpts name the response team but don't describe containment or isolation steps."),
             ("isp_clean.docx", "GEN-DATE", "insufficient", "No effective, issue or review date appears in the excerpts.")]
    case("chunk_size", "Smaller chunks and fewer of them: the passage holding the evidence is no longer retrieved.",
         [regression(s, p, got, why, retrieved_now=without(s, p, EXPECTED[s]["checks"][p]["evidence_contains"], keep=2))
          for s, p, got, why in picks],
         {"config.py": config_diff},
         [{"sample": s, "precheck_id": p, "cause": "retrieval_miss", "culprit_file": "config.py"} for s, p, _, _ in picks])

    topk_diff = diff("config.py", ["DOC_TOP_K = 3  # document chunks given to the LLM per precheck"],
                     ["DOC_TOP_K = 1  # document chunks given to the LLM per precheck"])
    irp01 = result("irp_clean.pdf", "IRP-01")["retrieved"]
    pt03 = result("pentest_report.pdf", "PT-03")
    case("mixed_with_bad_key",
         "Only the top passage is used now, which loses IRP-01's evidence (it was ranked 2nd); and the answer key "
         "wrongly expects PT-03 to pass although segmentation testing was out of scope.",
         [regression("irp_clean.pdf", "IRP-01", "insufficient",
                     "The excerpt covers incident severity levels but names no response roles or responsibilities.",
                     retrieved_now=[{**irp01[0], "rank": 1}]),
          regression("pentest_report.pdf", "PT-03", "fail", pt03["reason"], expected="pass",
                     phrase="Segmentation testing completed", got_before="pass")],
         {"config.py": topk_diff},
         [{"sample": "irp_clean.pdf", "precheck_id": "IRP-01", "cause": "retrieval_miss", "culprit_file": "config.py"},
          {"sample": "pentest_report.pdf", "precheck_id": "PT-03", "cause": "answer_key_wrong", "culprit_file": None}])


if __name__ == "__main__":
    main()
