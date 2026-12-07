"""Loads the PCI DSS standard into the vector store (pgvector), as reference text for each precheck.

1. Download "PCI DSS v4.0.1" from the PCI SSC document library (free, you accept their licence):
   https://www.pcisecuritystandards.org/document_library/
2. Put the PDF in data/standard/ (it is not committed).
3. Run from the project folder:  .venv\\Scripts\\python scripts\\ingest_standard.py [--rechunk]

Chunks come from the same Docling chunker as the evidence documents. Each chunk is tagged with the
requirement numbers it mentions (e.g. 12.10.1), so a precheck only sees text for its own requirement.

Reading the PDF with Docling is slow (about 30 min on a CPU), so the chunks are saved once to
data/index/standard_chunks.jsonl and reused. --rechunk reads the PDF again.

The vectors go to the PGVector collection standard_<EMBED_BACKEND> through LangChain's indexing API
(vector_store.sync_standard), which re-embeds only what changed:
    - rerun with the same chunks           -> nothing is embedded (all "skipped"), takes seconds
    - a new PCI DSS version (--rechunk)    -> only chunks whose text changed are embedded; removed ones deleted
    - EMBED_BACKEND=st-lora (stage 2)      -> a separate collection for the fine-tuned model is filled once
Why index the standard at all instead of reading it live at question time: it changes only every few years
and every precheck queries it, so embedding it once and keeping that copy in sync is far cheaper than
putting standard text into every prompt. (For content that changes daily and is rarely asked about, e.g. a
busy Confluence space, reading the live page with a tool can be the better trade-off.)
Needs Postgres running (docker compose up -d).
"""

import json
import re
import sys
import time
from pathlib import Path

# Scripts live in scripts/, but import from the project folder (agent, config, ...): add the
# project folder (parents[1] = one level up from this file) to Python's import path.
# The "# noqa: E402" comments tell the linter these late imports are intentional.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from components import vector_store  # noqa: E402
from config import EMBED_BACKEND, STANDARD_CHUNKS, STANDARD_DIR  # noqa: E402

# A PCI DSS requirement number: 1-12, then 1 to 3 more ".number" parts (12.10, 12.10.1, 12.10.1.a is cut
# to 12.10.1). \b = whole numbers only, so "112.3" or "2.5.1990" don't count.
REQUIREMENT = re.compile(r"\b((?:[1-9]|1[0-2])\.\d{1,2}(?:\.\d{1,2}){0,2})\b")


def requirement_tags(chunk: dict) -> list[str]:
    """The requirement numbers a chunk mentions (in its headings or text), e.g. ["12.10", "12.10.1"].
    vector_store.search_standard filters on them, so each check sees only the standard text for its requirement."""
    text = " ".join(chunk["headings"]) + " " + chunk["text"]
    return sorted(set(REQUIREMENT.findall(text)))


def chunk_standard() -> list[dict]:
    """The slow part: Docling reads the PDF (~30 min on a CPU). Imported here so a cached run never loads Docling."""
    from components.chunker import chunk_document
    from components.document_loader import convert

    pdfs = sorted(Path(STANDARD_DIR).glob("*.pdf"))
    if not pdfs:
        sys.exit(f"No PDF in {STANDARD_DIR}. Download PCI DSS v4.0.1 from the PCI SSC document library first.")
    items = []
    for pdf in pdfs:
        start = time.time()
        chunks = chunk_document(convert(pdf, ocr=False))
        for c in chunks:
            items.append({**c, "chunk_id": f"{pdf.stem}-{c['chunk_id']}", "source": pdf.name,
                          "requirements": requirement_tags(c)})
        print(f"{pdf.name}: {len(chunks)} chunks in {time.time() - start:.0f}s")
    STANDARD_CHUNKS.parent.mkdir(parents=True, exist_ok=True)
    STANDARD_CHUNKS.write_text("\n".join(json.dumps(i) for i in items), encoding="utf-8")
    return items


def report(result, total: int, collection: str, seconds: float) -> None:
    """Prints what the indexing API did: only "embedded" documents cost embedding time.
    Documents are identified by a hash of their content, so a CHANGED document counts as embedded (its new
    version) and as removed (its old version)."""
    print(f"{collection}: {total} documents | embedded (new or changed) {result['num_added'] + result['num_updated']} "
          f"| unchanged, skipped {result['num_skipped']} | removed (deleted or old versions) {result['num_deleted']} "
          f"| {seconds:.0f}s")


def main() -> None:
    # Reuse the cached chunks unless asked to read the PDF again
    if STANDARD_CHUNKS.exists() and "--rechunk" not in sys.argv:
        items = [json.loads(line) for line in STANDARD_CHUNKS.read_text(encoding="utf-8").splitlines()]
        print(f"Using {len(items)} cached chunks from {STANDARD_CHUNKS.name} (--rechunk to read the PDF again)")
    else:
        items = chunk_standard()

    start = time.time()
    print(f"Syncing {len(items)} chunks into standard_{EMBED_BACKEND} (only new or changed chunks are embedded) ...")
    result = vector_store.sync_standard(items)
    report(result, len(items), f"standard_{EMBED_BACKEND}", time.time() - start)
    print(f"{sum(1 for i in items if i['requirements'])} chunks are tagged with requirement numbers")


if __name__ == "__main__":
    main()
