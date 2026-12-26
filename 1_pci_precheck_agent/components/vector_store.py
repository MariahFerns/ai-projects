"""The vector store: LangChain's PGVector (Postgres + pgvector), searched through LangChain retrievers.

Two kinds of collection, one per embedding model (EMBED_BACKEND), so base and fine-tuned vectors never mix:
    evidence_<backend>  chunks of the uploaded evidence; every chunk's metadata has its review's thread_id
    standard_<backend>  the PCI DSS standard (scripts/ingest_standard.py), tagged with requirement numbers

PGVector keeps all collections in two tables it creates itself: langchain_pg_collection (one row per
collection) and langchain_pg_embedding (one row per chunk: id, text, embedding vector(768), cmetadata JSONB).

A search goes through a retriever: store.as_retriever(search_type=..., search_kwargs=...). For the evidence
the search type comes from RETRIEVAL_SEARCH_TYPE ("hybrid" by default: BM25 keywords + the vector search, merged by
EnsembleRetriever; or "mmr": relevant AND varied; or "similarity": the k most similar chunks); the standard and the
playbook always use similarity.
Filters on the metadata keep a search inside one review, or inside one requirement of the standard.
Retrievers return LangChain Documents (page_content + metadata), in rank order, without scores.

Optional two-stage retrieval for the evidence (RERANK=on; off by default, see config.py): the vector search fetches RERANK_FETCH_K candidates and the
cross-encoder BAAI/bge-reranker-base (components/reranker.py) reorders them, keeping the best k. LangChain's
ContextualCompressionRetriever + CrossEncoderReranker chain the two. The standard and the playbook don't
rerank: the standard search is already limited to one requirement, and the playbook is small.

Keeping the index in step with its sources (why the standard and the playbook use LangChain's indexing API):
An index is a COPY of the documents, made when they were embedded. When a source changes, the copy is stale
until it's re-embedded, and re-embedding costs time (here CPU; with a paid embedding API, money). The
alternative is to read the live source at question time (e.g. a Confluence page fetched by a tool): always
current, but every question then pays LLM tokens for the page text and relies on the source's own search.
For fairly stable content queried often (the standard, the playbook), indexing wins, so the job is to keep
re-indexing cheap: LangChain's index() with a record manager stores a hash of every document it wrote;
on the next run it skips unchanged documents (no embedding), re-embeds only new or changed ones, and deletes
documents that were removed from the source. Rebuilding everything after one small edit would re-embed all
1,088 standard chunks (about 10 minutes on a CPU) for nothing.
Uploaded evidence doesn't need this: once submitted it never changes (a new version is a new upload and a
new review), so each review is written once (see add_documents).

Compared with Chroma (the usual local vector store), and why pgvector:
    - The vectors live in the same Postgres as the LangGraph checkpoints, the client memory, the reviews and the
      analytics views: one database to run, back up and secure, instead of a second store to keep in step.
    - Filters are plain SQL on JSONB metadata (one review's chunks, one requirement's section), with an HNSW
      index and iterative scans so a filtered search still returns k results.
    - The vectors can be joined with the rest of the data in SQL (e.g. find_evidence_text's plain text search
      reads the same rows). Chroma would be simpler for a single-script demo, but here it would add a system,
      not remove one. LangChain's retriever interface is the same for both, so the choice stays swappable.
"""

import hashlib
import json
import re
from functools import lru_cache

from langchain_classic.indexes import SQLRecordManager
from langchain_core.documents import Document
from langchain_core.callbacks import CallbackManagerForRetrieverRun
from langchain_core.indexing import IndexingResult, index
from langchain_core.retrievers import BaseRetriever
from langchain_postgres import PGVector
from psycopg.types.json import Jsonb

from components.embeddings import NomicEmbeddings
from config import (EMBED_BACKEND, EMBED_DIM, HYBRID_BM25_WEIGHT, HYBRID_VECTOR_SEARCH, MMR_FETCH_K, MMR_LAMBDA,
                    RERANK, RERANK_FETCH_K, RETRIEVAL_SEARCH_TYPE, SQLALCHEMY_URL)
from storage.pg_records import _execute  # our own tables (documents) and the index statement


@lru_cache(maxsize=None)  # one store object per collection, reused (it holds a database engine)
def _store(kind: str) -> PGVector:
    store = PGVector(
        embeddings=NomicEmbeddings(),
        connection=SQLALCHEMY_URL,
        collection_name=f"{kind}_{EMBED_BACKEND}",  # e.g. evidence_fastembed, standard_st-lora
        embedding_length=EMBED_DIM,  # typed vector(768) column: needed for the HNSW index below
        use_jsonb=True,  # metadata as JSONB, so it can be filtered ($eq, $like, ...)
        # HNSW (Hierarchical Navigable Small World) + a metadata filter: by default pgvector takes the nearest vectors of the WHOLE table from
        # the index and filters afterwards, so a filtered search could return fewer than k chunks.
        # Iterative scans keep reading the index until k rows pass the filter (pgvector 0.8+).
        # pool_pre_ping: test a pooled connection before using it, so one that died when Postgres restarted
        # is replaced instead of failing the next query (a long-running worker would otherwise hit it)
        engine_args={"connect_args": {"options": "-c hnsw.iterative_scan=strict_order"}, "pool_pre_ping": True},
    )
    # PGVector creates its tables but no vector index. HNSW = approximate nearest-neighbour index;
    # vector_cosine_ops matches PGVector's default distance (cosine). IF NOT EXISTS: safe to repeat.
    _execute("CREATE INDEX IF NOT EXISTS langchain_pg_embedding_hnsw "
             "ON langchain_pg_embedding USING hnsw (embedding vector_cosine_ops)")
    return store


@lru_cache(maxsize=None)
def _record_manager(kind: str) -> SQLRecordManager:
    """LangChain's record of what is in a collection: one row per indexed document (its id, a hash of its
    content + metadata, and its source id), in the table upsertion_record of the same Postgres database.
    One namespace per collection, so the base and fine-tuned models' collections are tracked separately."""
    manager = SQLRecordManager(namespace=f"pgvector/{kind}_{EMBED_BACKEND}", db_url=SQLALCHEMY_URL,
                               engine_kwargs={"pool_pre_ping": True})  # see _store
    manager.create_schema()  # creates the table if it doesn't exist yet (safe to repeat)
    return manager


def _sync_collection(kind: str, docs: list[Document], source_id_key: str) -> IndexingResult:
    """Makes the collection match `docs` while embedding as little as possible (LangChain's indexing API).

    `docs` must be the WHOLE source (e.g. every playbook entry): cleanup="full" deletes any document that
    isn't in this run, so entries removed from the source disappear from the index too.
    source_id_key: the metadata field that names where a document came from (one playbook entry, one chunk).
    Returns counts: num_added (embedded), num_skipped (unchanged: not embedded), num_deleted. Each document's id
    is the backend plus a hash of its content and metadata (_document_key), so a changed document is added as new and its old version deleted
    (it shows as added + deleted, not as "updated")."""
    manager = _record_manager(kind)
    keys = manager.list_keys()
    if len(keys) != _collection_rows(kind):
        # The records and the stored vectors disagree, and index() trusts the records. Start both empty:
        # - rows without records (a collection filled before the indexing API was used, with our own ids):
        #   index() would add every document again next to them;
        # - records without rows (the collection was dropped but its records were kept, seen on 2026-12-07 with
        #   standard_st-lora): index() would skip those documents as "unchanged" and never embed them again.
        _store(kind).delete_collection()
        _store(kind).create_collection()
        manager.delete_keys(keys)
    return index(docs, manager, _store(kind), cleanup="full", source_id_key=source_id_key,
                 key_encoder=_document_key)


def _document_key(doc: Document) -> str:
    """The id index() gives a document: a hash of its text and metadata, as by default, but prefixed with the
    embedding backend. PGVector's id is unique across ALL collections, and on a clash its upsert replaces the
    vector while keeping the old collection. With the default key the same chunk had the same id in
    standard_fastembed and standard_st-lora, so indexing the fine-tuned model overwrote the base model's vectors
    (2026-12-07). Like the evidence ids (add_documents), these now name the backend."""
    payload = doc.page_content + "\x00" + json.dumps(doc.metadata, sort_keys=True, default=str)
    return f"{EMBED_BACKEND}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def _collection_rows(kind: str) -> int:
    """How many vectors the collection holds (0 if it doesn't exist)."""
    rows = _execute("SELECT count(*) AS n FROM langchain_pg_embedding e "
                    "JOIN langchain_pg_collection c ON c.uuid = e.collection_id WHERE c.name = %s",
                    (f"{kind}_{EMBED_BACKEND}",))
    return rows[0]["n"]


def _bm25_tokens(text: str) -> list[str]:
    """Lowercase words and numbers: "Date, Value = 10 January 2026" -> date, value, 10, january, 2026."""
    return re.findall(r"\w+", text.lower())


class BM25ChunkRetriever(BaseRetriever):
    """Keyword search (BM25, through rank_bm25) over a fixed list of chunks, as a LangChain retriever, so
    LangChain's EnsembleRetriever can merge it with the vector search.

    Why our own ~20 lines and not LangChain's BM25Retriever: that one lives in langchain-community, which is
    being retired (it warns on import). The scoring itself is rank_bm25's, the merging is LangChain's.
    Built per search from one review's chunks (a few dozen), so there's no keyword index to keep in step."""

    docs: list[Document]
    k: int = 3

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        # BM25Plus, not the usual BM25Okapi: with only a few chunks (a screenshot is 1-3), Okapi gives a word
        # found in every chunk (the repeated title) a NEGATIVE weight, so every score can end up <= 0. A first
        # version dropped those and returned nothing for pictures. BM25Plus keeps every word weight positive.
        from rank_bm25 import BM25Plus

        if not self.docs:
            return []
        scores = BM25Plus([_bm25_tokens(d.page_content) for d in self.docs]).get_scores(_bm25_tokens(query))
        ranked = sorted(range(len(self.docs)), key=lambda i: -scores[i])
        return [self.docs[i] for i in ranked[: self.k]]


def _review_documents(metadata_filter: dict | None) -> list[Document]:
    """All evidence chunks of the review named in the filter ({"thread_id": {"$eq": ...}}), for BM25."""
    thread_id = ((metadata_filter or {}).get("thread_id") or {}).get("$eq")
    if not thread_id:
        raise ValueError("Keyword (BM25) search needs one review: a {'thread_id': {'$eq': ...}} filter")
    rows = _execute("SELECT e.document AS text, e.cmetadata AS meta FROM langchain_pg_embedding e "
                    "JOIN langchain_pg_collection c ON c.uuid = e.collection_id "
                    "WHERE c.name = %s AND e.cmetadata->>'thread_id' = %s",
                    (f"evidence_{EMBED_BACKEND}", thread_id))
    return [Document(page_content=r["text"], metadata=r["meta"]) for r in rows]


def _retriever(kind: str, k: int, metadata_filter: dict | None, search_type: str | None = None,
               lambda_mult: float = MMR_LAMBDA, rerank: bool = False, rerank_fetch_k: int | None = None,
               hybrid_vector: str | None = None, bm25_weight: float | None = None):
    """A LangChain retriever over one collection. search_type defaults to RETRIEVAL_SEARCH_TYPE for the evidence
    (the measured search) and to similarity for the other collections; scripts/compare_retrieval.py passes it
    explicitly to compare similarity, MMR and reranking.
    rerank: fetch RERANK_FETCH_K candidates (or rerank_fetch_k), then let the BAAI/bge-reranker-base
    cross-encoder keep the best k."""
    search_type = search_type or (RETRIEVAL_SEARCH_TYPE if kind == "evidence" else "similarity")
    fetch = (rerank_fetch_k or RERANK_FETCH_K) if rerank else k  # with reranking, the search only proposes candidates
    if search_type in ("hybrid", "bm25") and kind == "evidence":
        retriever = _keyword_retriever(k, fetch, metadata_filter, search_type, lambda_mult,
                                       hybrid_vector or HYBRID_VECTOR_SEARCH,
                                       HYBRID_BM25_WEIGHT if bm25_weight is None else bm25_weight)
        return _with_reranker(retriever, k) if rerank else retriever
    search_kwargs = {"k": fetch}
    if metadata_filter:  # no filter = search the whole collection
        search_kwargs["filter"] = metadata_filter
    if search_type == "mmr":
        # MMR only: first fetch the fetch_k (20) chunks most similar to the query, then pick k of them one
        # by one, each time taking the chunk with the best balance of "similar to the query" and "different
        # from the chunks already picked". lambda_mult sets that balance: 1 = only relevance (same as plain
        # similarity), 0 = only variety, 0.5 = equal weight. (|= adds these keys to the dict.)
        # Before reranking, MMR picks 20 varied candidates out of twice as many.
        search_kwargs |= {"fetch_k": max(MMR_FETCH_K, 2 * fetch), "lambda_mult": lambda_mult}
    retriever = _store(kind).as_retriever(search_type=search_type, search_kwargs=search_kwargs)
    return _with_reranker(retriever, k) if rerank else retriever


def _keyword_retriever(k: int, fetch: int, metadata_filter: dict | None, search_type: str, lambda_mult: float,
                       hybrid_vector: str, bm25_weight: float):
    """search_type "bm25": keywords only. "hybrid": keywords + the vector search (hybrid_vector: mmr or similarity),
    merged by LangChain's EnsembleRetriever with Reciprocal Rank Fusion: each chunk scores weight / (60 + rank) in
    each list it appears in, so a chunk ranked well by both wins, and one found by only one can still make it.

    Why it might help: the embeddings match MEANING, so a terse table cell like "Date, Value = 10 January 2026"
    is a weak match for "document effective date, issue date, last reviewed date", and a glossary paragraph about
    dates can outrank it. BM25 matches the WORDS ("date"), and favours short chunks that contain them."""
    docs = _review_documents(metadata_filter)
    bm25 = BM25ChunkRetriever(docs=docs, k=fetch)
    if search_type == "bm25" or not docs:
        return bm25
    from langchain_classic.retrievers import EnsembleRetriever

    vector = _retriever("evidence", fetch, metadata_filter, search_type=hybrid_vector, lambda_mult=lambda_mult)
    return EnsembleRetriever(retrievers=[bm25, vector], weights=[bm25_weight, 1 - bm25_weight])


def _with_reranker(retriever, k: int):
    # LangChain built-ins: the compression retriever runs the vector search, then hands the candidates to
    # CrossEncoderReranker, which scores each (query, chunk) pair with the BAAI/bge-reranker-base model
    # (components/reranker.py) and keeps the top k, best first
    from langchain_classic.retrievers import ContextualCompressionRetriever
    from langchain_classic.retrievers.document_compressors import CrossEncoderReranker

    from components.reranker import FastembedCrossEncoder

    return ContextualCompressionRetriever(
        base_compressor=CrossEncoderReranker(model=FastembedCrossEncoder(), top_n=k), base_retriever=retriever)


def _to_dicts(docs: list[Document]) -> list[dict]:
    """Documents -> the plain dicts the rest of the agent uses (metadata + text + rank, best first).
    Plain dicts can go into the graph state and Postgres; LangChain Document objects would need converting."""
    return [{**d.metadata, "text": d.page_content, "rank": n} for n, d in enumerate(docs, start=1)]


# ---------- uploaded evidence ----------

def add_documents(thread_id: str, documents: list[dict], chunks: list[dict]) -> None:
    """Stores a review's files (our `documents` table) and their chunks with embeddings (PGVector).

    Safe to run again for the same review (LangGraph may re-run a node, e.g. on resume): the files are
    rewritten, and each chunk has a fixed id, so PGVector updates it instead of adding a duplicate.
    No indexing API / record manager here: submitted evidence never changes after upload, so there is nothing
    to keep in sync; fixed ids already make repeated writes harmless."""
    _execute("DELETE FROM documents WHERE thread_id = %s", (thread_id,))
    _execute(
        "INSERT INTO documents (doc_id, thread_id, position, file_name, classification) VALUES (%s, %s, %s, %s, %s)",
        [(d["doc_id"], thread_id, d["position"], d["file_name"], Jsonb(d.get("classification"))) for d in documents],
        many=True,
    )
    if not chunks:
        return
    docs = [Document(page_content=c["text"], metadata={
        "thread_id": thread_id, "doc_id": c["doc_id"], "file_name": c["file_name"], "chunk_id": c["chunk_id"],
        "page": c["page"], "headings": c["headings"], "location": c["location"],
        "suspicious": bool(c.get("suspicious")),  # flagged by the injection rail (components/guardrails.py)
    }) for c in chunks]
    # PGVector embeds the texts with NomicEmbeddings and inserts (or updates) them by id
    _store("evidence").add_documents(docs, ids=[f"{EMBED_BACKEND}:{thread_id}:{c['chunk_id']}" for c in chunks])


class FixedQueryRetriever(BaseRetriever):
    """Runs another retriever with its OWN query, whatever it's asked: one arm of the extra-queries ensemble."""

    retriever: BaseRetriever
    query: str

    def _get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]:
        return self.retriever.invoke(self.query)


def search_evidence(thread_id: str, query: str, k: int, rerank: bool | None = None,
                    extra_queries: list[str] | None = None, **retriever_options) -> list[dict]:
    """The k chunks of this review (all its files) that best answer the query, best first.
    rerank: None = the RERANK setting (BAAI/bge-reranker-base over RERANK_FETCH_K candidates); True/False to force.
    extra_queries: a check's fixed rewordings (catalog `extra_queries`): each is searched the same way, and the
    lists are merged with the main one by LangChain's EnsembleRetriever (Reciprocal Rank Fusion; the main query
    keeps half the weight). Corrective retrieval without an LLM call: a client who writes "look at this policy
    again each year" never says "review frequency", and the catalog's query is written in the standard's words.
    retriever_options (search_type, lambda_mult) override the configured search, for comparisons."""
    rerank = RERANK if rerank is None else rerank
    retriever = _retriever("evidence", k, {"thread_id": {"$eq": thread_id}}, rerank=rerank, **retriever_options)
    if extra_queries:
        from langchain_classic.retrievers import EnsembleRetriever

        arms = [FixedQueryRetriever(retriever=retriever, query=q) for q in extra_queries]
        retriever = EnsembleRetriever(retrievers=[retriever, *arms],
                                      weights=[0.5] + [0.5 / len(arms)] * len(arms))
    return _to_dicts(retriever.invoke(query)[:k])  # [:k]: a merged search returns the union of its lists, best first


def search_package_evidence(thread_id: str, query: str, k: int, max_extra_files: int = 2,
                            extra_queries: list[str] | None = None) -> list[dict]:
    """search_evidence for a precheck, plus: every file of an evidence package gets a chance to be seen.

    What happened without it: a package of isp_unsigned.docx (the policy, 9 chunks) and approval_photo.jpg (the
    signed approval page, 1 chunk). For GEN-APPROVAL the top 3 of all 10 chunks all came from the Word file: its
    "5. Approval" section (which only says the signed page is filed separately), a policy section, and the
    glossary (MMR picks varied chunks). The photo's one chunk, the only one with "Approved by Daniel Okafor",
    never reached the LLM, which rightly said no approver was named. A small supporting file competes with a
    big main file on equal terms: the main file has many more chances to rank, and a one-chunk page that holds
    a bit of everything is not a sharp match for any single query. Yet a supporting file is exactly where
    packaged evidence usually is (the signed page, the screenshot).

    So: the top k as usual, then each file with NO chunk among them adds its single best match (at most
    max_extra_files, the closest first). One file: identical to search_evidence. Two files: at most one extra
    chunk per check. Extra chunks are marked added_for_file, so the app can say why they're there.
    Raising k for packages instead would cost more on every check and still not guarantee the small file a place."""
    hits = search_evidence(thread_id, query, k, extra_queries=extra_queries)
    files = [r["file_name"] for r in _execute("SELECT file_name FROM documents WHERE thread_id = %s ORDER BY position",
                                               (thread_id,))]
    missing = [f for f in files if f not in {h["file_name"] for h in hits}]
    if not missing:
        return hits
    extra = []
    for file_name in missing:  # the file's own best chunk, with its distance (lower = closer)
        found = _store("evidence").similarity_search_with_score(
            query, k=1, filter={"$and": [{"thread_id": {"$eq": thread_id}}, {"file_name": {"$eq": file_name}}]})
        extra += [(score, doc) for doc, score in found]
    extra = [doc for _, doc in sorted(extra, key=lambda pair: pair[0])[:max_extra_files]]
    return hits + [{**d.metadata, "text": d.page_content, "rank": len(hits) + n, "added_for_file": True}
                   for n, d in enumerate(extra, start=1)]


def find_evidence_text(thread_id: str, words: list[str], limit: int) -> list[dict]:
    """The review's chunks whose text contains EVERY one of `words` (case-insensitive), in document order.

    A plain text search, no embeddings: it reads the stored chunk text straight from PGVector's table. Its use is
    as an independent check on the retriever: "is this evidence in the document at all?" mustn't depend on the
    embeddings or search settings being examined (a broken retriever would also miss it in its own search)."""
    if not words:
        return []
    # ILIKE patterns: escape the LIKE wildcards (_ is a word character), then match anywhere in the chunk
    patterns = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in words]
    rows = _execute(
        "SELECT e.document AS text, e.cmetadata AS meta FROM langchain_pg_embedding e "
        "JOIN langchain_pg_collection c ON c.uuid = e.collection_id "
        "WHERE c.name = %s AND e.cmetadata->>'thread_id' = %s AND e.document ILIKE ALL(%s) "
        "ORDER BY e.cmetadata->>'file_name', e.cmetadata->>'chunk_id' "  # c000, c001, ...: document order
        "LIMIT %s",
        (f"evidence_{EMBED_BACKEND}", thread_id, patterns, limit))
    return [{**r["meta"], "text": r["text"]} for r in rows]


def delete_review(thread_id: str, chunk_ids: list[str]) -> None:
    """Removes a review's chunks from the vector store and its files from `documents` (test clean-up)."""
    _store("evidence").delete(ids=[f"{EMBED_BACKEND}:{thread_id}:{c}" for c in chunk_ids])
    _execute("DELETE FROM documents WHERE thread_id = %s", (thread_id,))


# ---------- saved analytics insights (agent/analytics.py) ----------
# The table analytics_insights holds each insight with its data; here only its text, so that a question worded
# differently ("which policy checks fail" vs "ISP failures") still finds what was learned before.

def _insight_id(insight_id: int) -> str:
    return f"{EMBED_BACKEND}:insight:{insight_id}"


def add_insight(insight_id: int, text: str, question: str, created_at: str) -> None:
    doc = Document(page_content=text, metadata={"insight_id": insight_id, "question": question,
                                                "created_at": created_at})
    _store("insights").add_documents([doc], ids=[_insight_id(insight_id)])


def search_insights(query: str, k: int = 3, min_score: float = 0.6) -> list[tuple[int, float]]:
    """(insight_id, relevance 0-1) of the saved insights closest to the query, best first, at least min_score.
    similarity_search_with_relevance_scores is LangChain's built-in (the retriever's score-threshold search uses
    it too, but drops the scores, which the page shows)."""
    hits = _store("insights").similarity_search_with_relevance_scores(query, k=k)
    return [(d.metadata["insight_id"], round(s, 3)) for d, s in hits if s >= min_score]


def delete_insight(insight_id: int) -> None:
    _store("insights").delete(ids=[_insight_id(insight_id)])


# ---------- past assessor corrections ----------
# Each 👎 correction is embedded with what it was about, so a precheck can be shown the corrections whose
# situation looks like the evidence it is judging (agent/nodes._pick_corrections), not just the newest ones.

_CORRECTION_FIELDS = ("doc_type", "precheck_id", "llm_verdict", "llm_reason", "correct_verdict", "assessor_reason",
                      "cause", "evidence")


def _correction_text(row: dict) -> str:
    """What is embedded: the evidence the agent judged and both sides' reasons (old rows have no evidence)."""
    evidence = f" Evidence: {row['evidence']}." if row.get("evidence") else ""
    return (f"{row.get('doc_type') or 'document'}.{evidence} The agent said {row['llm_verdict']}: "
            f"{row.get('llm_reason') or ''} The assessor corrected it to {row['correct_verdict']}: "
            f"{row.get('assessor_reason') or ''}")


def sync_corrections(rows: list[dict]) -> IndexingResult | None:
    """Makes the corrections collection match `rows` (EVERY correction): new ones are embedded, unchanged ones
    skipped, deleted ones removed (LangChain's indexing API, like the playbook). Called at the start of every
    review (agent/nodes.load_corrections), so it needs no backfill: a new EMBED_BACKEND fills its own collection on
    its first review. Cheap at tens or hundreds of rows (a hash comparison); at thousands, sync at write time."""
    if not rows and not _record_manager("corrections").list_keys(limit=1):
        return None  # nothing to index and nothing indexed: don't touch the collection
    docs = [Document(page_content=_correction_text(r),
                     metadata={"correction_id": str(r["id"]), "id": r["id"],
                               "created_at": r["created_at"].isoformat() if hasattr(r["created_at"], "isoformat")
                               else r["created_at"],
                               **{f: r.get(f) for f in _CORRECTION_FIELDS}})
            for r in rows]
    return _sync_collection("corrections", docs, source_id_key="correction_id")


def search_corrections(precheck_id: str, query: str, k: int) -> list[dict]:
    """The k corrections of one check whose situation is most like `query` (the evidence being judged), best
    first, as the rows recent_corrections returns (id, the correction's fields, created_at as text)."""
    docs = _retriever("corrections", k, {"precheck_id": {"$eq": precheck_id}}, search_type="similarity").invoke(query)
    return [{k_: v for k_, v in d.metadata.items() if k_ != "correction_id"} for d in docs]


# ---------- PCI DSS standard ----------

def _sections(requirements: list[str]) -> str:
    """["12.10.1", "12.10.4"] -> " 12.10 12.10.1 12.10.4 ": every tag plus its section, padded with spaces,
    so a $like filter on "% 12.10 %" finds chunks for requirement 12.10 or anything under it."""
    tags = set(requirements) | {".".join(r.split(".")[:2]) for r in requirements}
    return " " + " ".join(sorted(tags)) + " "


def sync_standard(items: list[dict]) -> IndexingResult:
    """Brings this model's standard collection in line with `items` (all chunks of the standard).
    After a new PCI DSS version, only the chunks whose text changed are re-embedded; chunks that no
    longer exist are deleted. Rerunning with the same chunks embeds nothing."""
    docs = [Document(page_content=i["text"], metadata={
        "chunk_id": i["chunk_id"], "page": i["page"], "requirements": i["requirements"],
        "sections": _sections(i["requirements"])}) for i in items]
    return _sync_collection("standard", docs, source_id_key="chunk_id")


def search_standard(query: str, section: str | None, k: int) -> list[dict]:
    """The k standard chunks that best answer the query, among chunks tagged with this requirement section
    (section "12.10" keeps chunks tagged 12.10 or 12.10.x), best first. section=None searches the whole
    standard (the chat uses that when a question names no requirement)."""
    metadata_filter = {"sections": {"$like": f"% {section} %"}} if section else None
    docs = _retriever("standard", k, metadata_filter).invoke(query)
    return _to_dicts(docs)


# ---------- remediation playbook (data/remediation_playbook.yaml, scripts/ingest_playbook.py) ----------

def sync_playbook(entries: list[dict]) -> IndexingResult:
    """Brings this model's playbook collection in line with `entries` (each {"id", "section", "precheck_id",
    "text"}): edit one entry in the YAML and only that entry is re-embedded; remove one and it's deleted."""
    docs = [Document(page_content=e["text"], metadata={k: e[k] for k in ("id", "section", "precheck_id")})
            for e in entries]
    return _sync_collection("playbook", docs, source_id_key="id")


def search_playbook(query: str, k: int, section: str | None = None, precheck_id: str | None = None) -> list[dict]:
    """The k playbook entries that best match the query. section: "prechecks" (remediation guidance) or
    "failure_patterns" (how the agent goes wrong); precheck_id limits it to one precheck's guidance."""
    conditions = [{field: {"$eq": value}} for field, value in (("section", section), ("precheck_id", precheck_id))
                  if value]
    metadata_filter = {"$and": conditions} if len(conditions) > 1 else (conditions[0] if conditions else None)
    return _to_dicts(_retriever("playbook", k, metadata_filter).invoke(query))


def get_playbook_entry(precheck_id: str) -> dict | None:
    """A precheck's guidance by id (exact lookup, no ranking): used by the client report."""
    docs = _store("playbook").similarity_search(precheck_id, k=1, filter={"precheck_id": {"$eq": precheck_id}})
    return _to_dicts(docs)[0] if docs else None
