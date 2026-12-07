"""Convert architecture documents (PDF/Word/PPT/HTML/MD) to Markdown with Docling, then chunk."""

from __future__ import annotations

from pathlib import Path

from ingestion.chunker import chunk_markdown

DOCLING_EXTS = {".pdf", ".docx", ".pptx", ".html", ".htm", ".xlsx"}
TEXT_EXTS = {".md", ".txt"}


def load_docs(folder: Path) -> list[dict]:
    if not folder.exists():
        print(f"Docs: {folder} does not exist, skipping")
        return []
    files = [p for p in sorted(folder.rglob("*")) if p.suffix.lower() in DOCLING_EXTS | TEXT_EXTS]
    converter = None
    chunks = []
    for path in files:
        rel = path.relative_to(folder).as_posix()
        try:
            if path.suffix.lower() in TEXT_EXTS:
                md = path.read_text(encoding="utf-8")
            else:
                if converter is None:  # Docling loads its models on first use, so only pay for it when needed
                    from docling.document_converter import DocumentConverter
                    converter = DocumentConverter()
                md = converter.convert(str(path)).document.export_to_markdown()
        except Exception as exc:  # one bad doc should not stop the rest
            print(f"  {rel}: FAILED ({exc})")
            continue
        file_chunks = chunk_markdown(md, source=rel)
        chunks += file_chunks
        print(f"  {rel}: {len(file_chunks)} chunks")
    return chunks
