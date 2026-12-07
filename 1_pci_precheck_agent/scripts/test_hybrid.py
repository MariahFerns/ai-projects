r"""Tests the keyword and hybrid evidence search (components/vector_store.py: BM25ChunkRetriever, and
RETRIEVAL_SEARCH_TYPE "bm25" / "hybrid" through LangChain's EnsembleRetriever). No LLM calls.

    .venv\Scripts\python scripts\test_hybrid.py

Needs Postgres running. Stores two small throw-away reviews and deletes them afterwards. Exit code 1 if a check fails.
"""

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from components import vector_store  # noqa: E402

failures = []
DATE_QUERY = "document effective date, issue date, last reviewed date, revision history"  # GEN-DATE's query
TITLE = "Bluepeak Payments Ltd - Security Awareness Training Records 2026\n"


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def store(thread_id: str, texts: list[str]) -> list[str]:
    """A review whose chunks are `texts` (c000, c001, ...), stored like load_document does."""
    doc_id = f"{thread_id}:d1"
    chunks = [{"doc_id": doc_id, "file_name": "test.docx", "chunk_id": f"d1-c{n:03}", "text": text, "page": 1,
               "headings": [], "location": f"test.docx, part {n + 1}"} for n, text in enumerate(texts)]
    vector_store.add_documents(thread_id, [{"doc_id": doc_id, "position": 1, "file_name": "test.docx"}], chunks)
    return [c["chunk_id"] for c in chunks]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    # The shape of the real miss (sat_records.docx, GEN-DATE): the date is a terse table cell, and longer
    # paragraphs that talk ABOUT dates and reviews are closer in meaning to the query
    review = f"hybrid-test-{uuid.uuid4().hex[:6]}"
    single = f"hybrid-test-{uuid.uuid4().hex[:6]}"
    ids = store(review, [
        TITLE + "Version, Value = 1.3. Document owner, Value = HR and Security. Date, Value = 10 January 2026",
        TITLE + "Appendix A. Glossary\nCardholder data: the primary account number, alone or with the cardholder "
                "name, expiration date or service code. Review: a check of a document for currency.",
        TITLE + "Appendix B. Related documents\nAccess Control Standard and Change Management Procedure. Each has "
                "its own owner, review cycle and revision history kept by the document owner.",
        TITLE + "4. Completion records\nA. Mensah completed training on 14 February 2026.",
    ])
    single_ids = store(single, [TITLE + "Approved by Daniel Okafor, Chief Executive Officer, 12 September 2026."])
    try:
        bm25 = vector_store.search_evidence(review, DATE_QUERY, 3, rerank=False, search_type="bm25")
        check("BM25 ranks the terse date cell first (it matches the words, not the meaning)",
              bm25 and bm25[0]["chunk_id"] == "d1-c000", str([h["chunk_id"] for h in bm25]))
        one = vector_store.search_evidence(single, DATE_QUERY, 3, rerank=False, search_type="bm25")
        check("BM25 on a one-chunk review (a photo) still returns that chunk",
              [h["chunk_id"] for h in one] == ["d1-c000"], str([h["chunk_id"] for h in one]))
        for vector in ("similarity", "mmr"):
            hybrid = vector_store.search_evidence(review, DATE_QUERY, 3, rerank=False, search_type="hybrid",
                                                  hybrid_vector=vector)
            found = [h["chunk_id"] for h in hybrid]
            check(f"hybrid (BM25 + {vector}) has the date chunk in the top 3", "d1-c000" in found, str(found))
            check(f"hybrid (BM25 + {vector}) returns exactly k chunks, ranked 1..k, no duplicates",
                  len(found) == 3 and len(set(found)) == 3 and [h["rank"] for h in hybrid] == [1, 2, 3])
        both = vector_store.search_evidence(single, DATE_QUERY, 3, rerank=False, search_type="hybrid")
        check("hybrid stays inside one review", {h["thread_id"] for h in both} == {single}, str(len(both)))
        empty = vector_store.search_evidence(f"hybrid-test-{uuid.uuid4().hex[:6]}", DATE_QUERY, 3, rerank=False,
                                             search_type="hybrid")
        check("hybrid on a review with no chunks returns nothing (no error)", empty == [])
        try:
            vector_store._retriever("evidence", 3, None, search_type="hybrid")
            refused = False
        except ValueError:
            refused = True
        check("keyword search without a review filter is refused (it would score every review's chunks)", refused)
    finally:
        vector_store.delete_review(review, ids)
        vector_store.delete_review(single, single_ids)
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
