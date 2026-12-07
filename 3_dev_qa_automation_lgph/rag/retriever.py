"""Local Chroma vector store with sentence-transformers embeddings."""

from __future__ import annotations

from functools import lru_cache

import config


@lru_cache(maxsize=1)
def _client():
    import chromadb

    config.CHROMA_DIR.mkdir(parents=True, exist_ok=True)
    return chromadb.PersistentClient(path=str(config.CHROMA_DIR))


@lru_cache(maxsize=1)
def _embedder():
    from chromadb.utils.embedding_functions import SentenceTransformerEmbeddingFunction

    return SentenceTransformerEmbeddingFunction(model_name=config.EMBEDDING_MODEL)


def get_collection(name: str):
    return _client().get_or_create_collection(name, embedding_function=_embedder(),
                                              metadata={"hnsw:space": "cosine"})


def reset_collection(name: str) -> None:
    try:
        _client().delete_collection(name)
    except Exception:
        pass  # did not exist


def add_chunks(name: str, chunks: list[dict], batch: int = 128) -> None:
    col = get_collection(name)
    seen = set()
    unique = [c for c in chunks if not (c["id"] in seen or seen.add(c["id"]))]
    for i in range(0, len(unique), batch):
        part = unique[i:i + batch]
        col.upsert(
            ids=[c["id"] for c in part],
            documents=[c["text"] for c in part],
            metadatas=[{"source": c["source"], "section": c.get("section", "")} for c in part],
        )


def retrieve(name: str, query: str, k: int | None = None) -> list[dict]:
    col = get_collection(name)
    if col.count() == 0:
        return []
    res = col.query(query_texts=[query], n_results=min(k or config.RAG_TOP_K, col.count()))
    return [
        {"collection": name, "source": meta["source"], "section": meta.get("section", ""),
         "text": doc[: config.RAG_CHUNK_CHARS], "score": round(1 - dist, 3)}
        for doc, meta, dist in zip(res["documents"][0], res["metadatas"][0], res["distances"][0])
    ]


def format_context(hits: list[dict]) -> str:
    if not hits:
        return "(no relevant context found in the knowledge base)"
    return "\n\n".join(f"[{i + 1}] source: {h['source']}\n{h['text']}" for i, h in enumerate(hits))
