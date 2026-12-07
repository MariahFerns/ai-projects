"""Step 1: Gemini writes synthetic evidence documents to train and test on.

The 9 hand-made samples are too few to train an embedding model. This writes 5 documents per
document type (30 in all): fictional companies, different writing styles, and some checks
deliberately broken. Each has a document-control table and near-miss sections (glossary,
revision history, related documents) that use the same words as the real answers.

Split by document: per type, 4 train and 1 test. The test set also includes the hand-made
samples, so evaluation is on documents the model never saw, like a new client's evidence.

Run from the project folder:  .venv\\Scripts\\python -m finetune.generate_corpus
"""

import json
import random
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel

from components.catalog import checks_for, document_types
from config import CORPUS_DIR
from finetune.gemini import ask_json, cached
from scripts.generate_samples import write_docx

DOCS_PER_TYPE = 5
COMPANIES = [
    "Northfield Card Services", "Tidewater Grocers", "Copperline Travel", "Ashgrove Health Clinics",
    "Brightwell Utilities", "Kestrel Logistics", "Meridian Ticketing", "Oakridge Hotels Group",
    "Silverbirch Insurance Brokers", "Lantern Coffee Co.", "Quayside Parking", "Fernhill University Shop",
    "Redwater Telecom", "Granite Peak Outdoor", "Bluebell Florists Online",
]
STYLES = [
    "concise corporate template with numbered sections",
    "long, formal and detailed, written by a compliance consultant",
    "plain English from a small business with little security staff",
    "bank-style with many cross-references and defined terms",
    "outsourced IT provider template adapted for the client",
]


class Block(BaseModel):
    kind: Literal["h", "p", "table"]
    text: str  # heading or paragraph text; empty for tables
    rows: list[list[str]]  # table rows, first row is the header; empty for "h" and "p"


class WrittenDocument(BaseModel):
    title: str
    blocks: list[Block]


def _prompt(doc_type: dict, company: str, style: str, checks: list[dict], broken: set[str]) -> str:
    lines = []
    for c in checks:
        action = "BREAK this one (make it realistically wrong or missing)" if c["id"] in broken else "satisfy it clearly"
        lines.append(f"- {c['id']} {c['title']}: {c['pass_criteria']} -> {action}")
    return (
        f"Today is {date.today():%d %B %Y}. Write a realistic, entirely fictional PCI DSS evidence document.\n"
        f"Document type: {doc_type['name']} ({doc_type['description']})\n"
        f"Organisation: {company} (fictional; invent people's names, do not use real people or real companies).\n"
        f"Style: {style}.\n\n"
        "Content rules, per precheck:\n" + "\n".join(lines) + "\n\n"
        "Also:\n"
        "- Start with a document-control table whose header row is exactly [Field, Value].\n"
        "- 6 to 10 sections with headings, 700 to 1200 words in total.\n"
        "- Include 2 or 3 near-miss sections that use similar words but do not answer the prechecks, e.g. a glossary, "
        "a revision history with older dates, related documents with their own owners, a distribution list.\n"
        "- Put the facts a precheck needs in normal prose or tables, not only in the title.\n"
        "Return blocks in order: kind 'h' for a heading, 'p' for a paragraph, 'table' with rows (first row is the header)."
    )


def main() -> None:
    CORPUS_DIR.mkdir(parents=True, exist_ok=True)
    rng = random.Random(42)  # same companies, styles and broken checks every run
    manifest = []
    for doc_type in document_types():
        checks = checks_for(doc_type["id"])
        for i in range(DOCS_PER_TYPE):
            company, style = rng.choice(COMPANIES), STYLES[i % len(STYLES)]
            broken = set(rng.sample([c["id"] for c in checks], k=rng.choice([0, 1, 1, 2])))
            slug = re.sub(r"[^a-z]+", "_", company.lower()).strip("_")
            doc_id = f"{doc_type['id']}_{i}_{slug}"
            key = f"corpus/{doc_id}"
            print(f"{'cached ' if cached(key) else 'writing'} {doc_id}  broken: {sorted(broken) or '-'}")
            written = ask_json(_prompt(doc_type, company, style, checks, broken), WrittenDocument, key)

            blocks = [("title", written["title"])]
            for b in written["blocks"]:
                if b["kind"] == "table" and b["rows"]:
                    width = max(len(r) for r in b["rows"])
                    blocks.append(("table", [r + [""] * (width - len(r)) for r in b["rows"]]))
                elif b["kind"] in ("h", "p") and b["text"].strip():
                    blocks.append((b["kind"], b["text"]))
            path = CORPUS_DIR / f"{doc_id}.docx"
            write_docx(path, blocks)
            manifest.append({"doc_id": doc_id, "file": path.name, "doc_type": doc_type["id"], "company": company,
                             "style": style, "broken": sorted(broken),
                             "split": "test" if i == DOCS_PER_TYPE - 1 else "train"})

    (CORPUS_DIR / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    train = sum(m["split"] == "train" for m in manifest)
    print(f"\n{len(manifest)} documents: {train} train, {len(manifest) - train} test -> {CORPUS_DIR}")


if __name__ == "__main__":
    main()
