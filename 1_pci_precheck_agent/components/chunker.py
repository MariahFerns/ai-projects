"""DoclingDocument -> chunks with Docling's HybridChunker.

The chunker follows the document structure: it splits by section, keeps table rows together and
merges small neighbouring pieces under the same heading, up to MAX_CHUNK_TOKENS (counted with the
embedding model's own tokenizer). Each chunk's text has its section headings in front
("6. Testing and review\nThis plan is tested ..."), which gives retrieval a strong signal.

Why chunk at all: the LLM gets only the few chunks relevant to each precheck (retrieval), not the
whole document. How the document is cut decides what retrieval can find.

Overlap, only where ONE item is split (SPLIT_OVERLAP_TOKENS):
    HybridChunker has no overlap: it cuts at structure boundaries, so chunks normally don't need one. But
    an item longer than MAX_CHUNK_TOKENS is cut by token count, wherever the limit falls, with nothing
    repeated. That happened with a firewall screenshot: OCR returned the whole rule table as ONE item, the
    chunker cut it mid-row, and rule 40 ended up half in one chunk ("40, Name = Admin SSH. 40, Source = MGMT")
    and half in the next ("10.30.0.0/24. 40, Destination = ... 40, Comment = CHG-2315 ..."). The LLM read
    the halves apart and decided rule 40 had no comment (FW-04 came out insufficient instead of pass).
    So when two neighbouring chunks share an item, the second starts with the last ~40 tokens of the first
    ("…" marks the repeated part), and a row or sentence cut at the boundary is whole in one chunk.
    Not overlap everywhere (a sliding window): ordinary chunks end at a structure boundary and need none,
    and repeating text in every chunk would add tokens to every prompt and near-duplicate chunks competing
    in retrieval, for no gain.
    Evidence is chunked at every review, so this applies at once. The standard's chunks are cached in
    data/index/standard_chunks.jsonl and only change if scripts/ingest_standard.py chunks the PDF again.
"""

import re
from functools import lru_cache

from docling_core.transforms.chunker.hybrid_chunker import HybridChunker
from docling_core.transforms.chunker.tokenizer.huggingface import HuggingFaceTokenizer
from docling_core.types.doc import DoclingDocument
from transformers import AutoTokenizer

from config import EMBED_MODEL, MAX_CHUNK_TOKENS

SPLIT_OVERLAP_TOKENS = 40  # repeated at the start of a chunk that continues an item cut by the token limit
# The empty header line ("| - |", "| - | - | - |") Docling puts at the start of each window of a cut table
_WINDOW_HEADER = re.compile(r"^\|(?:[ \t]*-[ \t]*\|)+[ \t]*\n")


@lru_cache(maxsize=1)  # build once per process (loading the tokenizer takes a moment)
def _chunker() -> HybridChunker:
    # Count tokens with Nomic's tokenizer, the model that will embed the chunks, so no chunk is
    # longer than the embedding model can read (it would be cut off silently).
    tokenizer = HuggingFaceTokenizer(tokenizer=AutoTokenizer.from_pretrained(EMBED_MODEL), max_tokens=MAX_CHUNK_TOKENS)
    # merge_peers=True: small neighbouring pieces with the same headings are joined into one chunk
    return HybridChunker(tokenizer=tokenizer, merge_peers=True)


def _tail(text: str, tokens: int) -> str:
    """returns the last ~40 tokens of the previous chunk, cut at whole words.
      That text is put at the start of the next chunk when one long item has been split across both."""
    count = _chunker().tokenizer.count_tokens  # the Nomic embedding tokenizer
    words = text.split()
    for start in range(len(words) - 1, -1, -1): # walk backwards from the last word
        if count(" ".join(words[start:])) >= tokens:
            return " ".join(words[start:])
    return text


def chunk_document(doc: DoclingDocument) -> list[dict]:
    """Returns plain dicts (easy to store in the graph state and in JSON):
    [{"chunk_id": "c000", "page": 1, "headings": [...], "location": "page 1", "text": "..."}, ...]"""
    chunker = _chunker()
    chunks = []
    previous_items, previous_text = set(), ""
    for n, chunk in enumerate(chunker.chunk(dl_doc=doc)):
        # A chunk is made of document items (paragraphs, table cells, ...); each item knows its page(s)
        items = {item.self_ref for item in chunk.meta.doc_items}
        # A table too long for one chunk is cut into windows, and Docling starts every window with an empty header
        # line ("| - |", one "- |" per column). After the repeated tail below, that put the marker inside the cut row
        # ("FW-005, Source zone = Office | - | (non-CDE)", 2026-12-15), so the row still wasn't whole. Dropped.
        own_text = chunk.text = _WINDOW_HEADER.sub("", chunk.text)
        # The same item in this chunk and the one before = one item cut by the token limit (see the module
        # docstring): start this chunk with the end of the previous one, so the cut row or sentence is whole here
        continues = bool(items & previous_items)
        if continues:
            chunk.text = f"…{_tail(previous_text, SPLIT_OVERLAP_TOKENS)} {own_text}"
        previous_items, previous_text = items, own_text
        pages = sorted({prov.page_no for item in chunk.meta.doc_items for prov in item.prov})
        headings = chunk.meta.headings or []  # the section path, e.g. ["5. Roles", "5.1 Incident lead"]
        page = pages[0] if pages else None  # DOCX has no pages
        chunks.append({
            "chunk_id": f"c{n:03d}",  # c000, c001, ...: ids the LLM can cite and the assessor can pick
            "page": page,
            "headings": headings,
            # where to find it, for people: page for PDFs, section for DOCX
            "location": f"page {page}" if page else f"section '{headings[-1]}'" if headings else "start",
            # contextualize() = headings + chunk text: this is what gets embedded and shown to the LLM
            "text": chunker.contextualize(chunk=chunk),
            **({"continues": f"c{n - 1:03d}"} if continues else {}),  # starts with the end of this chunk
        })
    return chunks
