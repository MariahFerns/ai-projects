"""PDF / DOCX / image (PNG, JPG) / spreadsheet (XLSX, CSV) -> DoclingDocument with Docling.

Docling reads the layout: headings, paragraphs, lists and tables (kept as tables), and runs OCR on
scanned pages and images. The first run downloads its layout and table models; after that they're cached.

Images (a screenshot of a firewall ruleset, a photo of a signed page) go through OCR into text, like a
scanned PDF page. Text, not the picture, is what the rest of the review works on, so every guardrail still
applies to an image: the card-number quarantine, PII masking and the injection scan all read text, and so
do the evidence search and the quote check. Sending the picture straight to a vision model would skip them.

Spreadsheets (an Excel training register, a CSV rule or scan export) need no OCR: Docling reads the cells
directly. Each sheet becomes a "page" and each block of filled cells a table, so they reach the chunker and the
row checks (components/tables.py) the same way as a table in a PDF or a screenshot. Old .xls files and other
spreadsheet formats aren't read: they're refused with a message asking for .xlsx or .csv.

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
SPREADSHEET_TYPES = {".xlsx", ".csv"}
SUPPORTED = {".pdf", ".docx"} | IMAGE_TYPES | SPREADSHEET_TYPES
# Spreadsheet formats clients also send, refused with a clearer message than "unsupported"
RESAVE_AS_XLSX = {".xls", ".xlsm", ".xlsb", ".ods", ".numbers"}


# Building a converter loads Docling's ML models, which is slow. lru_cache keeps one converter per
# setting (maxsize=2: one with OCR, one without) and reuses it for every later document.
@lru_cache(maxsize=2)
def _converter(ocr: bool) -> DocumentConverter:
    # Pipeline options apply to PDFs and images; DOCX files already contain their text and structure.
    # An image has no text layer at all, so it is always OCR'd, whatever `ocr` says.
    # allowed_formats: Docling would read more formats (HTML, PPTX, ...); only the supported ones are let through.
    return DocumentConverter(
        allowed_formats=[InputFormat.PDF, InputFormat.DOCX, InputFormat.IMAGE, InputFormat.XLSX, InputFormat.CSV],
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=PdfPipelineOptions(do_ocr=ocr)),
            InputFormat.IMAGE: ImageFormatOption(pipeline_options=PdfPipelineOptions(do_ocr=True)),
        })


def convert(path: str | Path, ocr: bool = True) -> DoclingDocument:
    """ocr=True for uploaded evidence (may be scanned); False for born-digital PDFs like the standard."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix in RESAVE_AS_XLSX:
        raise ValueError(f"Unsupported file type: {path.suffix} (save the spreadsheet as .xlsx or .csv)")
    if suffix not in SUPPORTED:  # fail early with a clear message
        raise ValueError(f"Unsupported file type: {path.suffix} (use PDF, DOCX, PNG, JPG, XLSX or CSV)")
    # .convert() returns a ConversionResult (status, timings, ...); .document is the parsed document
    return _converter(ocr).convert(str(path)).document


def sheet_names(path: str | Path) -> list[str] | None:
    """An Excel file's sheet names in order (Docling turns sheet N into page N), so a table's location can say
    "sheet 'Register'"; None for any other file."""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        return None
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True)
    try:
        return list(workbook.sheetnames)
    finally:
        workbook.close()
