r"""Tests GraphRAG (components/graph_rag.py): the requirement graph's structure, its queries, and the live layer.

    .venv\Scripts\python scripts\test_graph_rag.py

Needs data/index/pci_graph.graphml (scripts\build_graph.py) and Postgres (two throw-away reviews of a test client
are added for the live layer, then removed). No LLM calls. Exit code 1 if any check fails.
"""

import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from components import graph_rag as gr  # noqa: E402
from storage import pg_records as records  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    print("Static graph")
    g = gr.load_graph(live=False)
    kinds = {d.get("kind") for _, d in g.nodes(data=True)}
    check("nodes: requirements, prechecks, document types", {"requirement", "precheck", "document_type"} <= kinds)
    rel = gr.related_requirements("12.10.1", g)
    check("hierarchy: 12.10.1 is part of 12 and 12.10", rel["parents"] == ["12", "12.10"], str(rel["parents"]))
    check("12.10 has 12.10.1 among its sub-requirements", "12.10.1" in gr.related_requirements("12.10", g).get("children", []))
    check("cross-references from the standard's text: 12.10.1 refers to other requirements",
          bool(rel.get("references")), ", ".join(rel.get("references", [])))
    check("and is referred to by requirements outside 12.10", any(not r.startswith("12.10") for r in rel.get("referenced_by", [])),
          ", ".join(rel.get("referenced_by", [])))
    check("'4.0.1' (the standard's version) is not a requirement", not gr.is_requirement("4.0.1") and "req:4.0.1" not in g)
    irp = [c["id"] for c in gr.prechecks_for("12.10", g)]
    check("prechecks_for 12.10: the incident response plan checks", {"IRP-01", "IRP-04"} <= set(irp), ", ".join(irp))
    check("prechecks_for 12.1.2: ISP-02 on information security policies",
          [c["id"] for c in gr.prechecks_for("12.1.2", g)] == ["ISP-02"]
          and gr.prechecks_for("12.1.2", g)[0]["document_types"] == ["Information Security Policy"])
    path = gr.explain_path("IRP-01", "12.10", g)
    check("explain_path IRP-01 -> 12.10 in words", "checks" in path and "parent of" in path, path)
    check("requirements_in finds numbers in a question", gr.requirements_in("What relates to 12.10.1 and 3.3?") == ["12.10.1", "3.3"])

    print("\nLive layer (clients and reviews from Postgres)")
    client = f"Graphtest Payments {uuid.uuid4().hex[:4]} Ltd"
    threads = [f"graph-test-{uuid.uuid4().hex[:8]}" for _ in range(2)]
    try:
        for t in threads:
            records.update_run(t, file_name="policy.docx", source="test", status="needs rework",
                               classification={"organisation": client},
                               summary={"final_verdicts": {"ISP-02": "fail", "ISP-01": "pass", "GEN-DATE": "insufficient"}})
        gr._live_cache.update(at=0, graph=None)  # don't wait for the 60-second cache
        found = gr.repeat_failures(client=client, min_reviews=2)
        check("repeat_failures: ISP-02 and GEN-DATE didn't pass in both reviews, ISP-01 isn't listed",
              {f["precheck"] for f in found} == {"ISP-02", "GEN-DATE"}, str([(f["precheck"], f["reviews_not_passed"]) for f in found]))
        context = gr.requirement_context("12.1.2")
        check("requirement_context includes the test client's gap on 12.1.2", client in context and "ISP-02" in context,
              context.splitlines()[-1][:90])
        check("explain_path client -> requirement", "12.1.2" in gr.explain_path(client, "12.1.2"))
    finally:
        records._execute("DELETE FROM runs WHERE thread_id = ANY(%s)", (threads,))
        gr._live_cache.update(at=0, graph=None)

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
