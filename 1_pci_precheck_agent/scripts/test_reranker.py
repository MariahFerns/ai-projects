r"""Tests the reranker (components/reranker.py: the BAAI/bge-reranker-base cross-encoder, through fastembed) and
the two-stage evidence search (components/vector_store.py). No LLM calls.

    .venv\Scripts\python scripts\test_reranker.py

Needs Postgres running. Stores a small throw-away review and deletes it afterwards. Exit code 1 if a check fails.
The first run downloads the model (about 1 GB), then it's cached.
"""

import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from components import vector_store  # noqa: E402
from components.reranker import FastembedCrossEncoder  # noqa: E402
from config import RERANKER_MODEL  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


TEXTS = [
    "This policy applies to all employees, contractors and third parties of Bluepeak Payments Ltd.",
    "Passwords must be at least 12 characters long and changed when a compromise is suspected.",
    "Policy approval: this policy was approved by Daniel Okafor, Chief Information Security Officer, "
    "on 3 March 2026, and is owned by the Security team.",
    "The approval of firewall rule changes follows the change management process in section 9.",
    "Document history: version 2.1, reviewed in February 2026 with no material changes.",
]


def main() -> None:
    print(f"Model: {RERANKER_MODEL}")
    started = time.perf_counter()
    model = FastembedCrossEncoder()
    query = "Who approved the policy, and when?"
    scores = model.score([(query, t) for t in TEXTS])
    check("the approval passage scores highest", max(range(len(TEXTS)), key=scores.__getitem__) == 2,
          ", ".join(f"{s:.1f}" for s in scores))
    check("one score per pair, also for pairs of two queries",
          len(model.score([(query, TEXTS[0]), ("password length", TEXTS[1]), (query, TEXTS[2])])) == 3)
    print(f"      (model loaded and scored in {time.perf_counter() - started:.1f} s)")

    thread_id = f"rerank-test-{uuid.uuid4().hex[:8]}"
    chunks = [{"doc_id": f"{thread_id}:d1", "file_name": "policy.docx", "chunk_id": f"c{i:03d}", "page": 1,
               "headings": [], "location": f"policy.docx, part {i}", "text": t} for i, t in enumerate(TEXTS)]
    vector_store.add_documents(thread_id, [{"doc_id": f"{thread_id}:d1", "position": 1, "file_name": "policy.docx"}],
                               chunks)
    try:
        plain = vector_store.search_evidence(thread_id, query, 2, rerank=False, search_type="similarity")
        reranked = vector_store.search_evidence(thread_id, query, 2, rerank=True, search_type="similarity")
        check("rerank=True returns k chunks, ranked 1..k", [c["rank"] for c in reranked] == [1, 2])
        check("the reranker puts the approval passage first", reranked[0]["chunk_id"] == "c002",
              f"similarity: {[c['chunk_id'] for c in plain]}, reranked: {[c['chunk_id'] for c in reranked]}")
        check("rerank=False is the plain vector search (unchanged)",
              [c["chunk_id"] for c in plain] == [c["chunk_id"] for c in
                                                 vector_store.search_evidence(thread_id, query, 2, rerank=False,
                                                                              search_type="similarity")])
        check("reranking stays inside one review (the thread filter holds)",
              all(c["thread_id"] == thread_id for c in reranked))
    finally:
        vector_store.delete_review(thread_id, [c["chunk_id"] for c in chunks])

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
