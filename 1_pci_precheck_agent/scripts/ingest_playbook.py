r"""Loads data/remediation_playbook.yaml into the vector store (PGVector collection playbook_<model>).

Each precheck entry and each failure pattern becomes one searchable document. Rerun after editing the YAML:
LangChain's indexing API (vector_store.sync_playbook) compares each entry with what was indexed last time,
re-embeds only the entries you changed or added, deletes the ones you removed, and skips the rest. That is
the production way to keep an index in step with a changing source without re-embedding everything.
Run from the project folder:  .venv\Scripts\python scripts\ingest_playbook.py
"""

import sys
import time
from pathlib import Path

import yaml

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from components import vector_store  # noqa: E402
from components.catalog import load_catalog  # noqa: E402
from config import BASE_DIR, EMBED_BACKEND  # noqa: E402

PLAYBOOK_FILE = BASE_DIR / "data" / "remediation_playbook.yaml"


def entries() -> list[dict]:
    """The YAML as searchable texts: a heading line plus the fields, so the text alone makes sense."""
    playbook = yaml.safe_load(PLAYBOOK_FILE.read_text(encoding="utf-8"))
    catalog = load_catalog()
    titles = {c["id"]: c["title"] for c in catalog["common_checks"]}
    titles |= {c["id"]: c["title"] for t in catalog["document_types"] for c in t["checks"]}
    out = []
    for p in playbook["prechecks"]:
        text = (f"Remediation guidance for precheck {p['id']} ({titles.get(p['id'], '')}).\n"
                f"Good evidence: {p['good_evidence']}\nCommon gaps: {p['common_gaps']}\n"
                f"How the client fixes it: {p['client_fix']}\nExample wording: {p['example_wording']}")
        out.append({"id": p["id"], "section": "prechecks", "precheck_id": p["id"], "text": text})
    for f in playbook["failure_patterns"]:
        text = (f"Known agent failure pattern {f['id']}: {f['name']} (root cause: {f['root_cause']}).\n"
                f"Symptoms: {f['symptoms']}\nHow to confirm: {f['how_to_confirm']}\n"
                f"Fix: {f['fix']} (fix type: {f['fix_type']})")
        out.append({"id": f["id"], "section": "failure_patterns", "precheck_id": "", "text": text})
    return out


def report(result, total: int, collection: str, seconds: float) -> None:
    """Prints what the indexing API did: only "embedded" documents cost embedding time.
    Documents are identified by a hash of their content, so a CHANGED document counts as embedded (its new
    version) and as removed (its old version)."""
    print(f"{collection}: {total} documents | embedded (new or changed) {result['num_added'] + result['num_updated']} "
          f"| unchanged, skipped {result['num_skipped']} | removed (deleted or old versions) {result['num_deleted']} "
          f"| {seconds:.0f}s")


def main() -> None:
    items = entries()
    start = time.time()
    report(vector_store.sync_playbook(items), len(items), f"playbook_{EMBED_BACKEND}", time.time() - start)


if __name__ == "__main__":
    main()
