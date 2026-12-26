"""Compares retriever search types on the samples: similarity vs MMR vs reranking with the BAAI/bge-reranker-base
cross-encoder (no LLM calls, so it's free; the reranker runs locally on the CPU, and its time is measured).

For every sample file and evidence package with an answer key, the files are chunked and stored in the
vector store, then each expected check's retrieval_query is run through the LangChain retriever with
each search type. A hit = one of the k retrieved chunks contains the answer key's proving phrase
(the same "retrieval hit" scripts/run_samples.py reports). The test chunks are deleted afterwards.

Writes reports/retrieval_search_types.json (another embedding backend or the hard set get a suffix,
e.g. retrieval_search_types_st-lora_hard.json). Run from the project folder:
    .venv\\Scripts\\python scripts\\compare_retrieval.py [--set hard|independent]
"""

import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from components import vector_store  # noqa: E402
from components.catalog import checks_for  # noqa: E402
from components.chunker import chunk_document  # noqa: E402
from components.document_loader import convert  # noqa: E402
from config import (BASE_DIR, DEFAULT_EMBED_BACKEND, DOC_TOP_K, EMBED_BACKEND, MMR_FETCH_K,  # noqa: E402
                    RERANK_FETCH_K, RERANKER_MODEL, SAMPLES_DIR)

# the hard set: scripts/generate_hard_samples.py; the independent set: written by another model (samples/independent)
SAMPLE_SETS = {"main": SAMPLES_DIR, "hard": SAMPLES_DIR / "hard", "independent": SAMPLES_DIR / "independent"}

# The variants to compare: name -> retriever options. "rerank from n": the vector search proposes n candidates,
# then the BAAI/bge-reranker-base cross-encoder keeps the best k (the agent's default: from RERANK_FETCH_K = 10)
VARIANTS = {
    "similarity": {"search_type": "similarity", "rerank": False},
    "mmr (lambda 0.5)": {"search_type": "mmr", "lambda_mult": 0.5, "rerank": False},
    "mmr (lambda 0.7)": {"search_type": "mmr", "lambda_mult": 0.7, "rerank": False},
    "rerank from 5": {"search_type": "similarity", "rerank": True, "rerank_fetch_k": 5},
    "rerank from 10": {"search_type": "similarity", "rerank": True, "rerank_fetch_k": 10},
    "rerank from 20": {"search_type": "similarity", "rerank": True, "rerank_fetch_k": 20},
    # Keywords: BM25 alone, and hybrid = BM25 + vector search merged by EnsembleRetriever (Reciprocal Rank Fusion)
    "bm25 only": {"search_type": "bm25"},
    "hybrid (bm25 + similarity)": {"search_type": "hybrid", "hybrid_vector": "similarity", "bm25_weight": 0.5},
    "hybrid (bm25 + mmr)": {"search_type": "hybrid", "hybrid_vector": "mmr", "bm25_weight": 0.5},
    "hybrid (bm25 0.3 + mmr)": {"search_type": "hybrid", "hybrid_vector": "mmr", "bm25_weight": 0.3},
    # The default search plus each check's catalog extra_queries, merged by Reciprocal Rank Fusion (the
    # placeholder True is replaced by the check's own list; a check without any searches as plain hybrid)
    "hybrid + extra queries": {"search_type": "hybrid", "hybrid_vector": "similarity", "bm25_weight": 0.5,
                               "extra_queries": True},
}


def load_cases(sample_dir: Path) -> dict:
    """name -> (files, answer key), for every sample and package that has checks to score."""
    expected = json.loads((sample_dir / "expected.json").read_text(encoding="utf-8"))
    packages = json.loads((sample_dir / "packages.json").read_text(encoding="utf-8"))
    cases = {name: ([name], exp) for name, exp in expected.items() if exp["checks"]}
    cases |= {name: (pkg["files"], pkg) for name, pkg in packages.items()}
    return cases


def index_case(thread_id: str, files: list[str], sample_dir: Path) -> list[str]:
    """Chunks the files like load_document does and stores them; returns the chunk ids (for clean-up)."""
    documents, chunks = [], []
    for position, name in enumerate(files, start=1):
        doc_id = f"{thread_id}:d{position}"
        for c in chunk_document(convert(sample_dir / name)):
            chunks.append({**c, "doc_id": doc_id, "file_name": name, "chunk_id": f"d{position}-{c['chunk_id']}",
                           "location": f"{name}, {c['location']}"})
        documents.append({"doc_id": doc_id, "position": position, "file_name": name})
    vector_store.add_documents(thread_id, documents, chunks)
    return [c["chunk_id"] for c in chunks]


def main() -> None:
    parser = argparse.ArgumentParser(description="Compare retriever search types on the samples (no LLM).")
    parser.add_argument("--set", dest="sample_set", choices=sorted(SAMPLE_SETS), default="main")
    parser.add_argument("--variants", nargs="+", choices=list(VARIANTS), metavar="NAME",
                        help="only these variants (quoted names); the report then goes to a _subset file")
    args = parser.parse_args()
    variants = {v: VARIANTS[v] for v in args.variants} if args.variants else VARIANTS
    sample_dir = SAMPLE_SETS[args.sample_set]
    cases = load_cases(sample_dir)
    hits = {v: 0 for v in variants}  # hit counts per variant
    seconds = {v: 0.0 for v in variants}  # search time per variant (reranking runs a model per candidate)
    vector_store.search_evidence("warm-up", "warm-up", 1, rerank=True)  # load both models before timing
    details, total, no_phrase = {}, 0, []  # details: per case and check, which variants hit
    for name, (files, exp) in cases.items():
        # A throw-away review id, so these test chunks are kept apart from real reviews (and deleted below)
        thread_id = f"compare-{uuid.uuid4().hex[:8]}"
        chunk_ids = index_case(thread_id, files, sample_dir)
        # The query each check searches with, exactly as the agent does (from the catalog)
        queries = {c["id"]: c["retrieval_query"] for c in checks_for(exp["doc_type"])}
        extra = {c["id"]: c.get("extra_queries") for c in checks_for(exp["doc_type"])}
        details[name] = {}
        try:  # try/finally: the clean-up runs even if a search fails
            for check_id, key in exp["checks"].items():
                phrase = (key.get("evidence_contains") or "").lower()
                if not phrase:  # nothing to find (e.g. a fail for something missing): "" is in every chunk, so skip it
                    no_phrase.append(f"{name} {check_id}")
                    continue
                row = {}
                # The same query through each variant; a hit = the proving phrase is in one of the k chunks
                for variant, options in variants.items():
                    started = time.perf_counter()
                    if options.get("extra_queries") is True:
                        options = {**options, "extra_queries": extra[check_id]}
                    found = vector_store.search_evidence(thread_id, queries[check_id], DOC_TOP_K, **options)
                    seconds[variant] += time.perf_counter() - started
                    row[variant] = any(phrase in c["text"].lower() for c in found)
                    hits[variant] += row[variant]
                details[name][check_id] = row
                total += 1
                if len(set(row.values())) > 1:  # the variants disagree on this check: worth seeing
                    print(f"  {name} {check_id}: " + ", ".join(f"{v} {'hit' if h else 'MISS'}" for v, h in row.items()))
        finally:
            vector_store.delete_review(thread_id, chunk_ids)  # don't leave test chunks in the store
        print(f"{name}: done")

    print(f"\nRetrieval hit rate over {total} checks (top {DOC_TOP_K}, MMR picks from {MMR_FETCH_K}, "
          f"reranker {RERANKER_MODEL}; the agent reranks from {RERANK_FETCH_K}):")
    if no_phrase:
        print(f"  (skipped {len(no_phrase)} check(s) whose answer key has no proving phrase: {', '.join(no_phrase)})")
    for variant, n in hits.items():
        print(f"  {variant:20} {n}/{total} = {n / total:.0%}   {seconds[variant] / total * 1000:6.0f} ms per search")
    suffix = ("" if EMBED_BACKEND == DEFAULT_EMBED_BACKEND else f"_{EMBED_BACKEND}") + \
             ("" if args.sample_set == "main" else f"_{args.sample_set}") + ("_subset" if args.variants else "")
    out = BASE_DIR / "reports" / f"retrieval_search_types{suffix}.json"
    out.write_text(json.dumps({"run_at": datetime.now().isoformat(timespec="seconds"), "embed_backend": EMBED_BACKEND,
                               "sample_set": args.sample_set,
                               "k": DOC_TOP_K, "fetch_k": MMR_FETCH_K, "reranker": RERANKER_MODEL,
                               "rerank_fetch_k": RERANK_FETCH_K, "checks": total, "skipped_no_phrase": no_phrase,
                               "hit_rate": {v: n / total for v, n in hits.items()},
                               "ms_per_search": {v: round(s / total * 1000) for v, s in seconds.items()},
                               "details": details}, indent=2),
                   encoding="utf-8")
    print(f"Saved {out.relative_to(BASE_DIR)}")


if __name__ == "__main__":
    main()
