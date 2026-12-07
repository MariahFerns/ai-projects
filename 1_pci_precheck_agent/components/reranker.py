"""The reranker: BAAI/bge-reranker-base, a cross-encoder, behind LangChain's reranking interface.

Two-stage retrieval:
    1. The vector search (pgvector) finds the RERANK_FETCH_K (20) chunks whose EMBEDDINGS are closest to the query.
       Fast, because each chunk was embedded once, on its own, when it was stored.
    2. The cross-encoder reads the query and each candidate TOGETHER and scores how well that chunk answers that
       query. More accurate (it sees both texts at once, word against word), but it has to run once per pair, so
       it only orders the 20 candidates, never the whole store. The best k go to the LLM.
It helps exactly where plain vector search falls short: the right chunk was found, but ranked 4th or lower.

The model: BAAI/bge-reranker-base (from BAAI, the makers of the bge embedding models; 278M parameters,
XLM-RoBERTa base, max 512 tokens per query + chunk pair, which our 256-token chunks fit). It's run as ONNX
through fastembed's TextCrossEncoder: the same library as the Nomic embeddings, no torch, so it works in
every image (the MCP server and the analyzer have no torch). The first use downloads about 1 GB, then it's cached.

LangChain does the reranking itself: CrossEncoderReranker (a document compressor) asks a BaseCrossEncoder to
score (query, text) pairs and keeps the top_n; ContextualCompressionRetriever puts it after the vector search
retriever (components/vector_store.py). FastembedCrossEncoder below is the small adapter that lets LangChain
call the fastembed model. LangChain's own HuggingFaceCrossEncoder would run the same BAAI model, but through
sentence-transformers, which needs torch.
"""

from functools import lru_cache

from langchain_classic.retrievers.document_compressors.cross_encoder import BaseCrossEncoder

from config import RERANKER_MODEL


@lru_cache(maxsize=1)  # one model per process, loaded on first use
def _model(model_name: str):
    from fastembed.rerank.cross_encoder import TextCrossEncoder  # imported here: loads only when reranking

    return TextCrossEncoder(model_name)


class FastembedCrossEncoder(BaseCrossEncoder):
    """LangChain's BaseCrossEncoder over fastembed's TextCrossEncoder (default model: BAAI/bge-reranker-base)."""

    def __init__(self, model_name: str = RERANKER_MODEL):
        self.model_name = model_name

    def score(self, text_pairs: list[tuple[str, str]]) -> list[float]:
        """One relevance score per (query, text) pair, higher = more relevant (raw model scores, not 0-1).
        LangChain sends pairs for one query; fastembed takes one query and its texts, so group by query."""
        scores: list[float] = [0.0] * len(text_pairs)
        by_query: dict[str, list[int]] = {}
        for i, (query, _) in enumerate(text_pairs):
            by_query.setdefault(query, []).append(i)
        for query, positions in by_query.items():
            texts = [text_pairs[i][1] for i in positions]
            for i, s in zip(positions, _model(self.model_name).rerank(query, texts)):
                scores[i] = float(s)
        return scores
