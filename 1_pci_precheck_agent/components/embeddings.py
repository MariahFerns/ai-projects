"""Nomic embeddings (adapted from ADVANCED/rag_langchain/components/embeddings.py).

An embedding turns a text into a vector (here 768 numbers) so that texts with similar meaning get
vectors pointing in similar directions. Retrieval = embed the query, find the closest chunk vectors.

Nomic expects "search_document: " on stored text and "search_query: " on queries.
Vectors are normalised to length 1, so a dot product is the cosine similarity.
EMBED_BACKEND "fastembed": base Nomic through fastembed (ONNX, no torch).
EMBED_BACKEND "st-lora": the stage 2 fine-tuned Nomic through sentence-transformers.

Both classes offer the same two methods, embed_documents() and embed_query(), so the rest of the
code never needs to know which backend is in use.
"""

from functools import lru_cache

import numpy as np
from langchain_core.embeddings import Embeddings

from config import EMBED_BACKEND, EMBED_MODEL


class FastembedNomic:
    def __init__(self, model_name: str = EMBED_MODEL):
        # Imported here, not at the top, so the library loads only when this backend is used
        from fastembed import TextEmbedding

        self.model = TextEmbedding(model_name)  # downloads the model on first use, then cached

    def _embed(self, texts: list[str]) -> np.ndarray:
        vectors = np.array(list(self.model.embed(texts)), dtype=np.float32)  # one row per text
        # Divide each row by its length -> every vector has length 1 (normalised)
        return vectors / np.linalg.norm(vectors, axis=1, keepdims=True)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        """Chunks to store and search. Returns a matrix: one normalised vector per text."""
        return self._embed(["search_document: " + t for t in texts])

    def embed_query(self, text: str) -> np.ndarray:
        """One search query. Returns a single normalised vector."""
        return self._embed(["search_query: " + text])[0]


class SentenceTransformerNomic(FastembedNomic):
    """The stage 2 fine-tuned Nomic (LoRA merged into the weights), loaded with sentence-transformers.

    Inherits embed_documents / embed_query (and so the prefixes); only loading and _embed differ."""

    def __init__(self, model_path: str):
        from sentence_transformers import SentenceTransformer

        # trust_remote_code: Nomic's model architecture is defined in code that ships with the model
        self.model = SentenceTransformer(model_path, trust_remote_code=True)

    def _embed(self, texts: list[str]) -> np.ndarray:
        return self.model.encode(texts, normalize_embeddings=True, batch_size=32).astype(np.float32)


class NomicEmbeddings(Embeddings):
    """Our Nomic embedder in LangChain's Embeddings interface, so LangChain components (the PGVector
    store in components/vector_store.py) can use it. It delegates to get_embedder(), so the Nomic
    prefixes, the normalisation and the EMBED_BACKEND choice are exactly the same as everywhere else.
    LangChain expects plain Python lists of floats, not numpy arrays, hence .tolist()."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return get_embedder().embed_documents(texts).tolist()

    def embed_query(self, text: str) -> list[float]:
        return get_embedder().embed_query(text).tolist()


@lru_cache(maxsize=1)  # one model per process: loading it is slow and it uses a lot of memory
def get_embedder():
    """The embedder chosen by EMBED_BACKEND in config/.env."""
    if EMBED_BACKEND == "fastembed":
        return FastembedNomic()
    if EMBED_BACKEND == "st-lora":
        from config import LORA_DIR

        return SentenceTransformerNomic(str(LORA_DIR / "merged"))
    raise ValueError(f"Unknown EMBED_BACKEND: {EMBED_BACKEND}")
