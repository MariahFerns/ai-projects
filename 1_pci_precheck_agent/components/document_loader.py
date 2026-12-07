"""PDF / DOCX / image (PNG, JPG) -> DoclingDocument with Docling.

Docling reads the layout: headings, paragraphs, lists and tables (kept as tables), and runs OCR on
scanned pages and images. The first run downloads its layout and table models; after that they're cached.

Images (a screenshot of a firewall ruleset, a photo of a signed page) go through OCR into text, like a
scanned PDF page. Text, not the picture, is what the rest of the review works on, so every guardrail still
applies to an image: the card-number quarantine, PII masking and the injection scan all read text, and so
do the evidence search and the quote check. Sending the picture straight to a vision model would skip them.

The result is a DoclingDocument: a structured tree of the document (sections, paragraphs, table cells,
with page numbers), not just a string. components/chunker.py turns it into chunks.
Used by agent/nodes.py (load_document) and scripts/ingest_standard.py.
"""

from functools import lru_cache
from pathlib import Path

from docling.datamodel.base_models import InputFormat
from docling.datamodel.pipeline_options import PdfPipelineOptions
from docling.document_converter import DocumentConverter, ImageFormatOption, PdfFormatOption
from docling_core.types.doc import DoclingDocument

IMAGE_TYPES = {".png", ".jpg", ".jpeg"}
SUPPORTED = {".pdf", ".docx"} | IMAGE_TYPES


# Building a converter loads Docling's ML models, which is slow. lru_cache keeps one converter per
# setting (maxsize=2: one with OCR, one without) and reuses it for every later document.
@lru_cache(maxsize=2)
def _converter(ocr: bool) -> DocumentConverter:
    # Pipeline options apply to PDFs and images; DOCX files already contain their text and structure.
    # An image has no text layer at all, so it is always OCR'd, whatever `ocr` says.
    return DocumentConverter(format_options={
        InputFormat.PDF: PdfFormatOption(pipeline_options=PdfPipelineOptions(do_ocr=ocr)),
        InputFormat.IMAGE: ImageFormatOption(pipeline_options=PdfPipelineOptions(do_ocr=True)),
    })


def convert(path: str | Path, ocr: bool = True) -> DoclingDocument:
    """ocr=True for uploaded evidence (may be scanned); False for born-digital PDFs like the standard."""
    path = Path(path)
    if path.suffix.lower() not in SUPPORTED:  # fail early with a clear message
        raise ValueError(f"Unsupported file type: {path.suffix} (use PDF, DOCX, PNG or JPG)")
    # .convert() returns a ConversionResult (status, timings, ...); .document is the parsed document
    return _converter(ocr).convert(str(path)).document
