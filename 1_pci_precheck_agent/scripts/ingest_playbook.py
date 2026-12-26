r"""Loads data/remediation_playbook.yaml (plus the approved data/playbook_learned.yaml) into the vector store (PGVector collection playbook_<model>).

Each precheck entry and each failure pattern becomes one searchable document. Rerun after editing the YAML:
LangChain's indexing API (vector_store.sync_playbook) compares each entry with what was indexed last time,
re-embeds only the entries you changed or added, deletes the ones you removed, and skips the rest. That is
the production way to keep an index in step with a changing source without re-embedding everything.
Run from the project folder:  .venv\Scripts\python scripts\ingest_playbook.py
"""

import sys
import time
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import playbook_wiki  # noqa: E402
from components import vector_store  # noqa: E402
from config import EMBED_BACKEND  # noqa: E402

# The entries are built in agent/playbook_wiki.py: the hand-written playbook plus the failure patterns a lead
# approved from the daily analysis (data/playbook_learned.yaml). Delete a learned entry and rerun to purge it.
entries = playbook_wiki.entries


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
