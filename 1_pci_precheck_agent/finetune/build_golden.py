"""Step 2: build the golden dataset (query, positive passage, hard negative) from the corpus.

1. Chunk every document with the agent's own Docling chunker, so the data matches what the agent retrieves.
2. Gemini labels, per document and precheck, which chunks hold the answer (the positives), and in the
   same call writes a near-miss passage per precheck for training documents (one call per document).
3. Gemini writes 3 paraphrases of each precheck's search query (training only; the test uses the
   agent's exact catalog query).
4. Hard negatives for each (query, positive), from three sources:
   - mined:     chunks the base Nomic retriever ranks highly for the query but that aren't positives,
                i.e. exactly the wrong chunks the agent picks today
   - generated: a Gemini near-miss passage: same topic and wording, missing the key fact
   - feedback:  assessor 👎 with cause "wrong passages": the retrieved chunks are negatives and the
                assessor's chosen passage is the positive (also 👍 rows where a wrong chunk ranked first)

Writes golden/train.jsonl (one triplet per line), golden/test.jsonl, golden/chunks/*.json and
golden/review.csv (30 random training rows to check by hand).

Run from the project folder:  .venv\\Scripts\\python -m finetune.build_golden
"""

import csv
import json
import random
from collections import Counter

import numpy as np
from pydantic import BaseModel

from components.catalog import checks_for, load_catalog
from components.chunker import chunk_document
from components.document_loader import convert
from components.embeddings import get_embedder
from config import CORPUS_DIR, GOLDEN_DIR, SAMPLES_DIR
from finetune.gemini import ask_json

MINED_PER_QUERY = 2  # hard negatives mined per (query, positive)
CHUNKS_DIR = GOLDEN_DIR / "chunks"


class CheckLabel(BaseModel):
    check_id: str
    chunk_ids: list[str]  # chunks that answer the precheck (the positives)
    near_miss: str  # training documents only: a look-alike passage without the answer; "" otherwise


class Labels(BaseModel):
    items: list[CheckLabel]


class Paraphrase(BaseModel):
    check_id: str
    queries: list[str]


class Paraphrases(BaseModel):
    items: list[Paraphrase]


# ---------- documents and chunks ----------

def load_documents() -> list[dict]:
    docs = [{**m, "path": CORPUS_DIR / m["file"], "source": "corpus"}
            for m in json.loads((CORPUS_DIR / "manifest.json").read_text(encoding="utf-8"))]
    expected = json.loads((SAMPLES_DIR / "expected.json").read_text(encoding="utf-8"))
    for file_name, exp in expected.items():
        if exp["doc_type"] and checks_for(exp["doc_type"]):  # skip meeting notes and the blank PDF
            docs.append({"doc_id": f"sample_{file_name.rsplit('.', 1)[0]}", "file": file_name,
                         "path": SAMPLES_DIR / file_name, "doc_type": exp["doc_type"], "split": "test",
                         "source": "sample"})
    return docs


def get_chunks(doc: dict) -> list[dict]:
    cache = CHUNKS_DIR / f"{doc['doc_id']}.json"
    if not cache.exists():
        CHUNKS_DIR.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(chunk_document(convert(doc["path"]))), encoding="utf-8")
    return json.loads(cache.read_text(encoding="utf-8"))


# ---------- Gemini: labels, paraphrases, near-misses ----------

def _chunk_list(chunks: list[dict]) -> str:
    return "\n\n".join(f"[{c['chunk_id']}]\n{c['text']}" for c in chunks)


def label_document(doc: dict, chunks: list[dict], checks: list[dict]) -> tuple[dict[str, list[str]], dict[str, str]]:
    """One Gemini call per document: the positives per precheck, plus (training documents) a near-miss
    passage per precheck. Returns ({check_id: [chunk_id]}, {check_id: near-miss text})."""
    near_miss_rule = (
        "Also, for each precheck that has answering chunks, write near_miss: a new passage of similar length "
        "that looks very similar to the answering text (same kind of section, same vocabulary and style) but "
        "does NOT contain the information the precheck needs, for example it talks about review without a "
        "frequency, or names a team without roles. Leave near_miss empty when there are no answering chunks."
        if doc["split"] == "train" else "Leave near_miss empty."
    )
    prompt = (
        "You label data for a retrieval system that prechecks PCI DSS evidence documents.\n"
        "For each precheck, list the chunk ids that contain the information an assessor needs to decide it, "
        "whether the answer is pass or fail. Use the smallest set that is enough. Return an empty list if the "
        "document doesn't address the precheck at all. Glossaries, related-document lists and revision "
        "histories count only if they really answer the precheck.\n"
        f"{near_miss_rule}\n\n"
        "Prechecks:\n" + "\n".join(f"- {c['id']}: {c['question']}" for c in checks) +
        f"\n\nDocument chunks:\n{_chunk_list(chunks)}"
    )
    labels = ask_json(prompt, Labels, f"labels/{doc['doc_id']}", temperature=0.3)
    valid = {c["chunk_id"] for c in chunks}
    positives = {item["check_id"]: [i for i in item["chunk_ids"] if i in valid] for item in labels["items"]}
    near_misses = {item["check_id"]: item["near_miss"] for item in labels["items"]
                   if item["near_miss"].strip() and positives.get(item["check_id"])}
    return positives, near_misses


def paraphrase_queries() -> dict[str, list[str]]:
    catalog = load_catalog()
    checks = catalog["common_checks"] + [c for t in catalog["document_types"] for c in t["checks"]]
    prompt = (
        "For each precheck below, write 3 different search queries an assessor might type to find the passage "
        "that answers it in an evidence document. Vary the wording; don't copy the given query or use "
        "requirement numbers.\n\n" +
        "\n".join(f"- {c['id']}: {c['question']} (current query: {c['retrieval_query']})" for c in checks)
    )
    result = ask_json(prompt, Paraphrases, "paraphrases")
    return {item["check_id"]: item["queries"][:3] for item in result["items"]}


# ---------- hard negatives mined with the base model ----------

def mine(query: str, chunks: list[dict], vectors: np.ndarray, positive_ids: set[str]) -> list[str]:
    scores = vectors @ get_embedder().embed_query(query)
    ranked = [chunks[i]["chunk_id"] for i in np.argsort(-scores)]
    return [cid for cid in ranked if cid not in positive_ids][:MINED_PER_QUERY]


# ---------- assessor feedback ----------

def feedback_triplets() -> list[dict]:
    # 👍 rows, 👎 "wrong passages", and 👎 whose thumbs-down analysis proposed a training pair a person approved
    # (never demo rows), from Postgres
    from storage.pg_records import feedback_rows

    rows = []
    for f in feedback_rows():
        if f["rating"] == "down" and f.get("correct_passage"):
            positive = f["correct_passage"]
            negatives = [r for r in f["retrieved"] if r["chunk_id"] != positive["chunk_id"]]
        elif f["rating"] == "up" and f.get("evidence_quote"):
            # a 👍 answer: the chunk with the quote is the positive; chunks ranked above it were wrong picks
            hit = next((i for i, r in enumerate(f["retrieved"]) if f["evidence_quote"].lower() in r["text"].lower()), None)
            if not hit:  # None, or already ranked first: nothing to learn
                continue
            positive, negatives = f["retrieved"][hit], f["retrieved"][:hit]
        else:
            continue
        rows += [{"query": f["query"], "positive": positive["text"], "negative": n["text"], "negative_source": "feedback",
                  "doc_id": f"feedback_{f['thread_id']}", "check_id": f["precheck_id"]} for n in negatives]
    return rows


# ---------- main ----------

def main() -> None:
    docs = load_documents()
    paraphrases = paraphrase_queries()
    catalog_query = {c["id"]: c["retrieval_query"] for t in [load_catalog()["common_checks"]] +
                     [t["checks"] for t in load_catalog()["document_types"]] for c in t}

    train, test, stats = [], [], Counter()
    for doc in docs:
        chunks = get_chunks(doc)
        checks = checks_for(doc["doc_type"])
        positives, generated = label_document(doc, chunks, checks)
        stats[f"{doc['split']}_docs"] += 1
        stats[f"{doc['split']}_checks_without_answer"] += sum(1 for c in checks if not positives.get(c["id"]))

        if doc["split"] == "test":
            for c in checks:
                if positives.get(c["id"]):
                    test.append({"doc_id": doc["doc_id"], "source": doc["source"], "check_id": c["id"],
                                 "query": catalog_query[c["id"]], "positive_ids": positives[c["id"]]})
            print(f"test   {doc['doc_id']}: {len(chunks)} chunks")
            continue

        by_id = {c["chunk_id"]: c["text"] for c in chunks}
        vectors = get_embedder().embed_documents([c["text"] for c in chunks])
        for c in checks:
            pos_ids = set(positives.get(c["id"], []))
            if not pos_ids:
                continue
            for query in [catalog_query[c["id"]], *paraphrases.get(c["id"], [])]:
                mined = mine(query, chunks, vectors, pos_ids)
                for pid in pos_ids:
                    negatives = [(by_id[m], "mined") for m in mined]
                    if c["id"] in generated:
                        negatives.append((generated[c["id"]], "generated"))
                    for text, source in negatives:
                        train.append({"query": query, "positive": by_id[pid], "negative": text,
                                      "negative_source": source, "doc_id": doc["doc_id"], "check_id": c["id"]})
        print(f"train  {doc['doc_id']}: {len(chunks)} chunks, {len(generated)} near-misses")

    try:
        from_feedback = feedback_triplets()
    except Exception as exc:  # e.g. Postgres is not running; the rest of the dataset is still valid
        print(f"\nWARNING: could not read assessor feedback from Postgres ({type(exc).__name__}); "
              "building without feedback pairs. Fix the connection and rerun to include them.")
        from_feedback = []
    train += from_feedback

    GOLDEN_DIR.mkdir(parents=True, exist_ok=True)
    for name, rows in (("train", train), ("test", test)):
        with open(GOLDEN_DIR / f"{name}.jsonl", "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)

    sample = random.Random(7).sample(train, min(30, len(train)))
    with open(GOLDEN_DIR / "review.csv", "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["check_id", "query", "positive", "negative_source", "negative", "positive_ok?", "negative_ok?"])
        writer.writerows([r["check_id"], r["query"], r["positive"], r["negative_source"], r["negative"], "", ""]
                         for r in sample)

    print("\nDocuments:", f"{stats['train_docs']} train, {stats['test_docs']} test")
    print("Prechecks with no answer in the document:", f"{stats['train_checks_without_answer']} train, "
          f"{stats['test_checks_without_answer']} test (skipped)")
    print("Train triplets:", len(train), dict(Counter(r["negative_source"] for r in train)))
    print("Test queries:", len(test), dict(Counter(r["source"] for r in test)))
    print(f"Wrote {GOLDEN_DIR}\\train.jsonl, test.jsonl, review.csv")


if __name__ == "__main__":
    main()
