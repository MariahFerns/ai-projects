"""GraphRAG: the relationships around PCI DSS requirements, as a graph (NetworkX), for questions RAG can't answer.

Vector RAG finds passages that SOUND like the question. It can't answer questions about how things CONNECT:
    "What else depends on 12.10.1?"  "Which prechecks test requirement 12.10?"
    "Which clients keep failing incident response checks?"  "How is ISP-02 related to 12.1.2?"
Those need relationships, so they live in a graph:

    requirement 12 --parent_of--> 12.10 --parent_of--> 12.10.1          (the numbering is a hierarchy)
    requirement 12.10.1 --references--> 12.10.4                         (the standard's text says "see 12.10.4")
    precheck IRP-01 --checks--> requirement 12.10.1                      (data/prechecks.yaml)
    document type incident_response_plan --has_check--> IRP-01
    client Bluepeak --submitted--> review <thread> --did_not_pass--> IRP-01   (live, from the runs table)

Two layers:
    STATIC  built by scripts/build_graph.py from the precheck catalog and the indexed standard text
            (data/index/standard_chunks.jsonl), saved as GraphML (data/index/pci_graph.graphml)
    LIVE    clients, reviews and what didn't pass, read from Postgres when the graph is loaded (cached 60 s),
            so new reviews show up without a rebuild

The answers are turned into short text (requirement_context) that goes into an LLM prompt next to the RAG
passages: the graph says what is connected, the passages say what the standard's text says.
"""

import json
import re
import time
from collections import Counter, defaultdict
from functools import lru_cache

import networkx as nx
import yaml

from config import BASE_DIR

GRAPH_FILE = BASE_DIR / "data" / "index" / "pci_graph.graphml"
STANDARD_CHUNKS = BASE_DIR / "data" / "index" / "standard_chunks.jsonl"
CATALOG = BASE_DIR / "data" / "prechecks.yaml"
LIVE_TTL = 60  # seconds the live layer (clients, reviews) is cached

# "Requirement 6.4.3", "Requirements 3.3.1 and 3.3.2", "see 12.10.4"
_MENTION = re.compile(r"(?:Requirements?|see|per|in)\s+((?:\d{1,2}(?:\.\d{1,2}){1,3})(?:\s*(?:,|and|or)\s*\d{1,2}(?:\.\d{1,2}){1,3})*)",
                      re.IGNORECASE)
_NUMBER = re.compile(r"\d{1,2}(?:\.\d{1,2}){1,3}")
# A line or heading that starts with a requirement number: "12.10.1 An incident response plan ..."
_STARTS_WITH = re.compile(r"^\s*(?:\|\s*)?(?:Requirement\s+)?(\d{1,2}(?:\.\d{1,2}){1,3})\b")


def is_requirement(number: str) -> bool:
    """1 to 12, up to four levels, no ".0" parts ("4.0.1" is the standard's version, not a requirement)."""
    if not re.fullmatch(r"\d{1,2}(\.\d{1,2}){0,3}", number or ""):
        return False  # e.g. "General" (the GEN-* checks)
    parts = number.split(".")
    return 1 <= int(parts[0]) <= 12 and all(p != "0" for p in parts[1:]) and len(parts) <= 4


def req(number: str) -> str:
    return f"req:{number}"


def _parents(number: str) -> list[str]:
    parts = number.split(".")
    return [".".join(parts[:i]) for i in range(1, len(parts))]


# ---------- build (static layer) ----------

def build_static_graph() -> nx.MultiDiGraph:
    g = nx.MultiDiGraph()

    def add_requirement(number: str) -> None:
        if req(number) in g:
            return
        g.add_node(req(number), kind="requirement", label=f"PCI DSS {number}")
        chain = [*_parents(number), number]
        for parent, child in zip(chain, chain[1:]):
            g.add_node(req(parent), kind="requirement", label=f"PCI DSS {parent}")
            if not g.has_edge(req(parent), req(child)):
                g.add_edge(req(parent), req(child), key="parent_of", relation="parent_of")

    # The standard: every requirement it mentions, and the cross-references between them.
    # A chunk's tags (ingest_standard.py) are ALL the numbers it mentions, so they can't tell which requirement
    # the text belongs to. That comes from the standard's layout instead: a requirement's text starts with its
    # number ("12.10.1 An incident response plan exists ..."), in a heading or at the start of a line, and the
    # chunks after it belong to it until the next number. Mentions inside that text ("see Requirement 12.10.4")
    # are its cross-references.
    refs = Counter()
    current = None
    for line in STANDARD_CHUNKS.read_text(encoding="utf-8").splitlines():
        chunk = json.loads(line)
        for n in chunk.get("requirements", []):
            if is_requirement(n):
                add_requirement(n)
        starts = [m.group(1) for text in [*chunk.get("headings", []), *chunk["text"].splitlines()]
                  if (m := _STARTS_WITH.match(text)) and is_requirement(m.group(1))]
        if starts:
            current = max(starts, key=lambda n: n.count("."))  # the most specific number this chunk starts
        if current is None:
            continue
        mentioned = {n for m in _MENTION.finditer(chunk["text"]) for n in _NUMBER.findall(m.group(1)) if is_requirement(n)}
        family = {current, *_parents(current)}
        for target in mentioned:
            # skip the requirement itself, its parents and its own sub-requirements (already parent_of edges)
            if target not in family and not target.startswith(current + "."):
                refs[(current, target)] += 1
    for (source, target), n in refs.items():
        add_requirement(target)
        g.add_edge(req(source), req(target), key="references", relation="references", weight=n)

    # The precheck catalog: document types -> prechecks -> requirements
    catalog = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    def add_check(check: dict, doc_type: str | None) -> None:
        node = f"check:{check['id']}"
        g.add_node(node, kind="precheck", label=f"{check['id']} {check['title']}", requirement=check["requirement"])
        if is_requirement(check["requirement"]):
            add_requirement(check["requirement"])
            g.add_edge(node, req(check["requirement"]), key="checks", relation="checks")
        if doc_type:
            g.add_edge(f"doctype:{doc_type}", node, key="has_check", relation="has_check")
    for check in catalog.get("common_checks", []):
        add_check(check, None)
    for doc_type in catalog.get("document_types", []):
        g.add_node(f"doctype:{doc_type['id']}", kind="document_type", label=doc_type["name"])
        for check in doc_type["checks"]:
            add_check(check, doc_type["id"])
        for check in catalog.get("common_checks", []):  # only the common checks this type uses (catalog.checks_for)
            if "common_checks" in doc_type and check["id"] not in doc_type["common_checks"]:
                continue
            g.add_edge(f"doctype:{doc_type['id']}", f"check:{check['id']}", key="has_check", relation="has_check")
    return g


def save_static_graph() -> nx.MultiDiGraph:
    g = build_static_graph()
    GRAPH_FILE.parent.mkdir(parents=True, exist_ok=True)
    nx.write_graphml(g, GRAPH_FILE)
    return g


# ---------- load (static + live) ----------

@lru_cache(maxsize=1)
def _static() -> nx.MultiDiGraph:
    return nx.read_graphml(GRAPH_FILE, force_multigraph=True) if GRAPH_FILE.exists() else build_static_graph()


_live_cache: dict = {"at": 0.0, "graph": None}


def load_graph(live: bool = True) -> nx.MultiDiGraph:
    """The static graph plus, if live, clients, reviews and the checks that didn't pass (from Postgres)."""
    if not live:
        return _static()
    if _live_cache["graph"] is not None and time.time() - _live_cache["at"] < LIVE_TTL:
        return _live_cache["graph"]
    g = _static().copy()
    try:
        from storage import pg_records as records

        rows = records._execute(
            "SELECT thread_id, file_name, created_at, classification->>'organisation' AS org, "
            "summary->'final_verdicts' AS verdicts FROM runs "
            "WHERE summary ? 'final_verdicts' AND classification->>'organisation' IS NOT NULL")
        for r in rows:
            client, review = f"client:{r['org']}", f"review:{r['thread_id']}"
            g.add_node(client, kind="client", label=r["org"])
            g.add_node(review, kind="review", label=f"{r['file_name']} ({r['created_at']:%Y-%m-%d})")
            g.add_edge(client, review, key="submitted", relation="submitted")
            for check_id, verdict in (r["verdicts"] or {}).items():
                if verdict != "pass" and f"check:{check_id}" in g:
                    g.add_edge(review, f"check:{check_id}", key="did_not_pass", relation="did_not_pass", verdict=verdict)
    except Exception:  # noqa: BLE001  (no database: the static graph still answers)
        pass
    _live_cache.update(at=time.time(), graph=g)
    return g


# ---------- queries ----------

def _label(g, node: str) -> str:
    return g.nodes[node].get("label", node)


def related_requirements(number: str, g=None) -> dict:
    """The requirement's parent chain, its sub-requirements, what it references and what references it."""
    g = g or load_graph(live=False)
    node = req(number)
    if node not in g:
        return {"requirement": number, "found": False}
    out = defaultdict(list)
    for _, target, data in g.out_edges(node, data=True):
        out["children" if data["relation"] == "parent_of" else "references"].append(target.split(":", 1)[1])
    for source, _, data in g.in_edges(node, data=True):
        if data["relation"] == "references":
            out["referenced_by"].append(source.split(":", 1)[1])
    return {"requirement": number, "found": True, "parents": _parents(number),
            **{k: sorted(set(v), key=_sort_key) for k, v in out.items()}}


def _sort_key(number: str) -> list[int]:
    return [int(p) for p in number.split(".") if p.isdigit()]


def prechecks_for(number: str, g=None) -> list[dict]:
    """Prechecks that test this requirement or one of its sub-requirements (12.10 -> IRP-01 on 12.10.1)."""
    g = g or load_graph(live=False)
    found = []
    for node, data in g.nodes(data=True):
        if data.get("kind") == "precheck":
            r = data.get("requirement", "")
            if r == number or r.startswith(number + "."):
                types = sorted(_label(g, s) for s, _, d in g.in_edges(node, data=True) if d["relation"] == "has_check")
                found.append({"id": node.split(":", 1)[1], "label": data["label"], "requirement": r, "document_types": types})
    return sorted(found, key=lambda c: c["id"])


def repeat_failures(client: str | None = None, min_reviews: int = 2, g=None) -> list[dict]:
    """Per client, the prechecks that didn't pass in at least min_reviews of their reviews (live layer)."""
    g = g or load_graph()
    result = []
    for node, data in g.nodes(data=True):
        if data.get("kind") != "client" or (client and client.lower() not in data["label"].lower()):
            continue
        counts = Counter()
        for _, review, d in g.out_edges(node, data=True):
            for _, check, d2 in g.out_edges(review, data=True):
                if d2["relation"] == "did_not_pass":
                    counts[check.split(":", 1)[1]] += 1
        for check_id, n in counts.most_common():
            if n >= min_reviews:
                result.append({"client": data["label"], "precheck": check_id, "reviews_not_passed": n,
                               "requirement": g.nodes[f"check:{check_id}"].get("requirement")})
    return result


def explain_path(a: str, b: str, g=None) -> str:
    """How two things connect, as text: 'IRP-01 checks 12.10.1; 12.10 is the parent of 12.10.1; ...'."""
    g = g or load_graph()
    nodes = {n.split(":", 1)[1]: n for n in g.nodes}
    start, end = nodes.get(a) or req(a), nodes.get(b) or req(b)
    if start not in g or end not in g:
        return f"No link found: {a if start not in g else b} isn't in the graph."
    try:
        path = nx.shortest_path(g.to_undirected(as_view=True), start, end)
    except nx.NetworkXNoPath:
        return f"{a} and {b} aren't connected."
    steps = []
    for x, y in zip(path, path[1:]):
        if g.has_edge(x, y):
            rel = next(iter(g.get_edge_data(x, y).values()))["relation"]
            steps.append(f"{_label(g, x)} {rel.replace('_', ' ')} {_label(g, y)}")
        else:
            rel = next(iter(g.get_edge_data(y, x).values()))["relation"]
            steps.append(f"{_label(g, y)} {rel.replace('_', ' ')} {_label(g, x)}")
    return "; ".join(steps)


def requirement_context(number: str) -> str:
    """Everything the graph knows about one requirement, as short text for an LLM prompt."""
    g = load_graph()
    rel = related_requirements(number, g)
    if not rel["found"]:
        return f"PCI DSS {number}: not in the requirement graph."
    lines = [f"PCI DSS {number}"]
    if rel["parents"]:
        lines.append(f"- part of: {', '.join(rel['parents'])}")
    for key, text in (("children", "sub-requirements"), ("references", "refers to"), ("referenced_by", "referred to by")):
        if rel.get(key):
            lines.append(f"- {text}: {', '.join(rel[key][:15])}" + (" …" if len(rel[key]) > 15 else ""))
    checks = prechecks_for(number, g)
    if checks:
        lines.append("- tested by prechecks: " + "; ".join(f"{c['label']} ({', '.join(c['document_types']) or 'every document'})"
                                                         for c in checks))
    failing = [f for f in repeat_failures(g=g, min_reviews=1)
               if f["requirement"] and (f["requirement"] == number or f["requirement"].startswith(number + "."))]
    if failing:
        lines.append("- recent reviews where these checks did not pass: "
                     + "; ".join(f"{f['client']} {f['precheck']} ({f['reviews_not_passed']}x)" for f in failing[:10]))
    return "\n".join(lines)


def requirements_in(text: str) -> list[str]:
    """Requirement numbers mentioned in a question ("what relates to 12.10.1?" -> ["12.10.1"])."""
    return [n for n in dict.fromkeys(_NUMBER.findall(text)) if is_requirement(n)]
