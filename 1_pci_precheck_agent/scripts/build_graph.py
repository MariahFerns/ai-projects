r"""Builds the static requirement graph for GraphRAG (components/graph_rag.py) and saves it as GraphML.

    .venv\Scripts\python scripts\build_graph.py

Reads data/prechecks.yaml and data/index/standard_chunks.jsonl (written by scripts\ingest_standard.py), writes
data/index/pci_graph.graphml. Run again after either changes. Clients and reviews aren't stored in the file:
they're read live from Postgres when the graph is loaded.
"""

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from components import graph_rag  # noqa: E402

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    g = graph_rag.save_static_graph()
    kinds = Counter(d.get("kind") for _, d in g.nodes(data=True))
    relations = Counter(d.get("relation") for _, _, d in g.edges(data=True))
    print(f"Saved {graph_rag.GRAPH_FILE.relative_to(ROOT)}: {g.number_of_nodes()} nodes, {g.number_of_edges()} edges")
    print("  nodes: " + ", ".join(f"{k} {n}" for k, n in kinds.most_common()))
    print("  edges: " + ", ".join(f"{k} {n}" for k, n in relations.most_common()))
