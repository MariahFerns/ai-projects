"""Step 4: measure retrieval before and after fine-tuning. Writes finetune/results.md.

Table 1, golden test set: for each test query, rank the chunks of its own document (as the agent does)
and check where the labelled answer chunks land. recall@1 and recall@3 (the agent reads the top 3),
MRR = average of 1 / rank of the first correct chunk. Compared:
  all-MiniLM-L6-v2 (a common default) | Nomic base | Nomic base + BM25 | Nomic fine-tuned | fine-tuned + BM25
Hybrid = reciprocal rank fusion of the vector ranking and a BM25 keyword ranking.
A train-set row is printed too: much better on train than on test means overfitting.

Table 2, the agent's real task on the hand-made samples: hit@3 = the top 3 chunks contain the phrase
that proves the answer (from samples/expected.json). Phrase-based, so the chunking can differ:
fixed-size character chunks vs Docling chunks, base vs fine-tuned.

Run from the project folder:  .venv\\Scripts\\python -m finetune.evaluate_retrieval
"""

import json
import re
from datetime import datetime

import numpy as np
from rank_bm25 import BM25Okapi
from sentence_transformers import SentenceTransformer

from components.catalog import load_catalog
from components.document_loader import convert
from config import DOC_TOP_K, EMBED_MODEL, FINETUNE_DIR, GOLDEN_DIR, LORA_DIR, MINILM_MODEL, SAMPLES_DIR

CHUNKS_DIR = GOLDEN_DIR / "chunks"
RRF_K = 60


class Ranker:
    def __init__(self, name: str, model_path: str | None, nomic: bool = True, hybrid: bool = False):
        self.name, self.hybrid, self.nomic = name, hybrid, nomic
        self.model = SentenceTransformer(model_path, trust_remote_code=True) if model_path else None
        self._doc_cache = {}

    def _encode(self, texts: list[str], prefix: str) -> np.ndarray:
        texts = [prefix + t for t in texts] if self.nomic else texts
        return self.model.encode(texts, normalize_embeddings=True, batch_size=32)

    def rank(self, key: str, chunks: list[str], query: str) -> list[int]:
        if key not in self._doc_cache:
            bm25 = BM25Okapi([re.findall(r"\w+", c.lower()) for c in chunks]) if self.hybrid else None
            self._doc_cache[key] = (self._encode(chunks, "search_document: "), bm25)
        vectors, bm25 = self._doc_cache[key]
        vector_rank = list(np.argsort(-(vectors @ self._encode([query], "search_query: ")[0])))
        if not self.hybrid:
            return vector_rank
        bm25_rank = list(np.argsort(-bm25.get_scores(re.findall(r"\w+", query.lower()))))
        fused = {i: 1 / (RRF_K + vector_rank.index(i)) + 1 / (RRF_K + bm25_rank.index(i)) for i in vector_rank}
        return sorted(fused, key=fused.get, reverse=True)


def metrics(ranker: Ranker, queries: list[dict]) -> dict:
    r1 = r3 = rr = 0
    for q in queries:
        chunks = q["chunks"]
        order = ranker.rank(q["doc_id"], [c["text"] for c in chunks], q["query"])
        positions = [pos for pos, i in enumerate(order) if chunks[i]["chunk_id"] in q["positive_ids"]]
        first = positions[0] if positions else len(order)
        r1 += first == 0
        r3 += first < DOC_TOP_K
        rr += 1 / (first + 1) if positions else 0
    n = len(queries)
    return {"recall@1": r1 / n, f"recall@{DOC_TOP_K}": r3 / n, "MRR": rr / n, "queries": n}


def load_chunks(doc_id: str) -> list[dict]:
    return json.loads((CHUNKS_DIR / f"{doc_id}.json").read_text(encoding="utf-8"))


def test_queries() -> list[dict]:
    rows = [json.loads(line) for line in (GOLDEN_DIR / "test.jsonl").read_text(encoding="utf-8").splitlines()]
    return [{**r, "chunks": load_chunks(r["doc_id"])} for r in rows]


def train_queries(limit: int = 150) -> list[dict]:
    """Catalog-query rows from training documents, to compare train vs test (overfitting check)."""
    catalog_queries = {c["retrieval_query"] for t in [load_catalog()["common_checks"]] +
                       [t["checks"] for t in load_catalog()["document_types"]] for c in t}
    grouped = {}
    for line in (GOLDEN_DIR / "train.jsonl").read_text(encoding="utf-8").splitlines():
        r = json.loads(line)
        if r["query"] in catalog_queries and not r["doc_id"].startswith("feedback_"):
            grouped.setdefault((r["doc_id"], r["query"]), set()).add(r["positive"])
    queries = []
    for (doc_id, query), positives in list(grouped.items())[:limit]:
        chunks = load_chunks(doc_id)
        ids = [c["chunk_id"] for c in chunks if c["text"] in positives]
        queries.append({"doc_id": doc_id, "query": query, "positive_ids": ids, "chunks": chunks})
    return queries


# ---------- Table 2: agent's task on the samples, phrase-based ----------

def fixed_size_chunks(text: str, size: int = 400, overlap: int = 80) -> list[str]:
    pieces, current = [], ""
    for line in (l for l in text.splitlines() if l.strip()):
        if current and len(current) + len(line) + 1 > size:
            pieces.append(current)
            current = current[-overlap:]
        current = f"{current}\n{line}" if current else line
    return pieces + ([current] if current else [])


def sample_hit_rate(ranker: Ranker, docling: bool) -> tuple[float, int]:
    expected = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))
    query_for = {c["id"]: c["retrieval_query"] for t in [load_catalog()["common_checks"]] +
                 [t["checks"] for t in load_catalog()["document_types"]] for c in t}
    hits = total = 0
    for file_name, exp in expected.items():
        if not exp["checks"]:
            continue
        doc_id = f"sample_{file_name.rsplit('.', 1)[0]}"
        if docling:
            chunks = [c["text"] for c in load_chunks(doc_id)]
        else:
            chunks = fixed_size_chunks(convert(SAMPLES_DIR / file_name).export_to_text())
        key = f"{doc_id}:{'docling' if docling else 'fixed'}"
        for check_id, e in exp["checks"].items():
            top = ranker.rank(key, chunks, query_for[check_id])[:DOC_TOP_K]
            hits += any(e["evidence_contains"].lower() in chunks[i].lower() for i in top)
            total += 1
    return hits / total, total


def main() -> None:
    tests, trains = test_queries(), train_queries()
    merged = str(LORA_DIR / "merged")
    rankers = [
        Ranker("all-MiniLM-L6-v2", MINILM_MODEL, nomic=False),
        Ranker("Nomic base", EMBED_MODEL),
        Ranker("Nomic base + BM25", EMBED_MODEL, hybrid=True),
        Ranker("Nomic fine-tuned", merged),
        Ranker("Nomic fine-tuned + BM25", merged, hybrid=True),
    ]
    by_source = {s: [q for q in tests if q["source"] == s] for s in ("corpus", "sample")}

    lines = [f"# Retrieval results ({datetime.now():%Y-%m-%d %H:%M})", "",
             f"## 1. Golden test set ({len(tests)} queries on {len({q['doc_id'] for q in tests})} unseen documents)", "",
             f"| Model | recall@1 | recall@{DOC_TOP_K} | MRR | recall@{DOC_TOP_K} generated docs | recall@{DOC_TOP_K} hand-made samples |",
             "|---|---|---|---|---|---|"]
    for r in rankers:
        m, mc, ms = metrics(r, tests), metrics(r, by_source["corpus"]), metrics(r, by_source["sample"])
        k = f"recall@{DOC_TOP_K}"
        lines.append(f"| {r.name} | {m['recall@1']:.0%} | {m[k]:.0%} | {m['MRR']:.3f} | {mc[k]:.0%} | {ms[k]:.0%} |")
        print(lines[-1])

    lines += ["", f"Overfitting check (catalog queries on {len(trains)} training-document queries):", "",
              "| Model | recall@1 train | recall@1 test |", "|---|---|---|"]
    for r in (rankers[1], rankers[3]):
        lines.append(f"| {r.name} | {metrics(r, trains)['recall@1']:.0%} | {metrics(r, tests)['recall@1']:.0%} |")
        print(lines[-1])

    lines += ["", "## 2. The agent's task on the hand-made samples (hit@3: the proving phrase is in the top 3)", "",
              "| Chunking | Model | hit@3 |", "|---|---|---|"]
    for chunking, docling, ranker in [("fixed-size, 400 chars", False, rankers[1]), ("Docling", True, rankers[0]),
                                      ("Docling", True, rankers[1]), ("Docling", True, rankers[3])]:
        rate, n = sample_hit_rate(ranker, docling)
        lines.append(f"| {chunking} | {ranker.name} | {rate:.0%} ({round(rate * n)}/{n}) |")
        print(lines[-1])

    (FINETUNE_DIR / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {FINETUNE_DIR / 'results.md'}")


if __name__ == "__main__":
    main()
