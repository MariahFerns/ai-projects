"""Small drawing helpers shared by app.py and pages/*.py, so every screen uses the same header, badges,
colours and icons. They only draw: no backend calls, no session state.

Text that comes from a document (an organisation name, a version) is HTML-escaped wherever it goes into
raw HTML (kv_grid). Everything else goes through Streamlit's own markdown, which doesn't render HTML.
"""

import html

import streamlit as st

# Verdict -> (label, badge colour, icon). The order is the order checks are listed in: problems first.
VERDICT = {
    "fail": ("Fail", "red", ":material/cancel:"),
    "insufficient": ("Insufficient", "orange", ":material/help:"),
    "pass": ("Pass", "green", ":material/check_circle:"),
}
VERDICT_ORDER = list(VERDICT)

# Review status -> (badge colour, icon). Statuses come from agent/review_service and the graph's summary.
STATUS = {
    "awaiting review": ("blue", ":material/rate_review:"),
    "needs document type": ("blue", ":material/help:"),
    "awaiting lead approval": ("violet", ":material/supervisor_account:"),
    "needs rework": ("orange", ":material/build:"),
    "ready for assessor": ("green", ":material/task_alt:"),
    "running": ("gray", ":material/progress_activity:"),
    "unsupported": ("gray", ":material/block:"),
    "unreadable": ("gray", ":material/visibility_off:"),
    "quarantined": ("red", ":material/gpp_bad:"),
}

# The causes an assessor can give for a 👎. The keys are stored in Postgres; stage 2 uses "wrong_chunks".
CAUSES = {
    "wrong_chunks": "Wrong passages retrieved",
    "wrong_judgement": "Right passages, wrong judgement",
    "bad_text": "Text was extracted badly",
    "unclear_check": "The precheck itself is unclear",
}

# The stages of a review, in order (ui.components.stepper)
STEPS = ["Upload", "Document type", "Prechecks", "Assessor review", "Client report"]

DISCLAIMER = ("Demo with synthetic documents for fictional companies. Not affiliated with any assessment firm "
              "or with the PCI Security Standards Council.")


def humanize(code: str | None) -> str:
    """firewall_ruleset -> Firewall ruleset"""
    return (code or "-").replace("_", " ").strip().capitalize() or "-"


def verdict_name(verdict: str) -> str:
    return VERDICT.get(verdict, (humanize(verdict),))[0]


def verdict_badge(verdict: str) -> None:
    label, color, icon = VERDICT.get(verdict, (humanize(verdict), "gray", None))
    st.badge(label, icon=icon, color=color)


def status_badge(status: str) -> None:
    color, icon = STATUS.get(status, ("gray", None))
    st.badge(status.capitalize() if status else "Unknown", icon=icon, color=color)


def page_header(title: str, subtitle: str | None = None) -> None:
    sub = f"<p>{html.escape(subtitle)}</p>" if subtitle else ""
    st.html(f'<div class="pc-header"><h1>{html.escape(title)}</h1>{sub}</div>')


def kv_grid(items: list[tuple[str, str | None]]) -> None:
    """Label above value, in a grid that wraps long values instead of cutting them off (unlike st.metric)."""
    cells = "".join(f'<div class="pc-fact"><div class="k">{html.escape(k)}</div>'
                    f'<div class="v">{html.escape(str(v) if v not in (None, "") else "-")}</div></div>'
                    for k, v in items)
    st.html(f'<div class="pc-facts">{cells}</div>')


def kpi(label: str, value, key: str, help: str | None = None) -> None:
    """A bordered count; key="kpi_fail" etc. colours the number (ui/theme.py)."""
    with st.container(key=f"kpi_{key}"):
        st.metric(label, value, border=True, help=help)


def stepper(current: int, skipped: tuple[int, ...] = ()) -> None:
    """The review's progress: steps before `current` are done, `current` is highlighted.
    current == len(STEPS) means everything is done."""
    parts = []
    for i, name in enumerate(STEPS):
        if i:
            parts.append(f'<span class="pc-line{" done" if i <= current else ""}"></span>')
        state = "skipped" if i in skipped else "done" if i < current else "current" if i == current else ""
        mark = "–" if i in skipped else "✓" if i < current else str(i + 1)
        parts.append(f'<span class="pc-step {state}"><span class="dot">{mark}</span>{html.escape(name)}</span>')
    st.html(f'<div class="pc-steps">{"".join(parts)}</div>')


def footer() -> None:
    st.html(f'<div class="pc-footer">{html.escape(DISCLAIMER)}</div>')


# ---------- What each check asks, and the value found (the review and summary screens) ----------
# One HTML table per group of checks: Requirement · Check · Asked · Found · Where · Verdict, the check's own cells
# spanning its asks' rows. HTML, not st.dataframe: a dataframe can't wrap a long value or span rows. Every value
# is document text, so every cell is escaped.

GENERAL_GROUP = "General: document control"
NOT_FOUND_NOTE = "not found in that passage: check it"


def found_items(r: dict) -> list[dict]:
    """The check's asks with their values (agent/nodes._check_found). A review from before the asks existed, or
    a check that couldn't run, gets one row from what it has: the title, and the quote (or the reason)."""
    if r.get("found"):
        return r["found"]
    return [{"ask": r.get("title") or r.get("precheck_id", "-"),
             "value": r.get("evidence_quote") or r.get("reason") or "-", "status": "legacy",
             "location": r.get("location")}]


def findings_table(results: list[dict]) -> str:
    """The HTML for one group's checks (draw it with st.html)."""
    esc = html.escape
    bodies = []
    for r in results:
        items = found_items(r)
        span = f' rowspan="{len(items)}"' if len(items) > 1 else ""
        label = VERDICT.get(r["verdict"], (humanize(r["verdict"]),))[0]
        verdict = f'<span class="pc-v {esc(r["verdict"])}">{esc(label)}</span>'
        if r.get("injection_suspected"):
            verdict += '<div class="pc-warn">⚠ possible prompt injection</div>'
        rows = []
        for i, f in enumerate(items):
            value = esc(f["value"])
            if f.get("status") == "not_stated":
                value = f'<span class="pc-ns">{value}</span>'
            elif f.get("status") == "unverified":
                value += f'<div class="pc-warn">⚠ {NOT_FOUND_NOTE}</div>'
            cells = [f'<td class="ask">{esc(f["ask"])}</td>', f'<td class="val">{value}</td>',
                     f'<td class="loc">{esc(f.get("location") or "-")}</td>']
            if i == 0:
                cells = [f'<td{span} class="req">{esc(str(r["requirement"]))}</td>',
                         f'<td{span} class="chk"><b>{esc(r["precheck_id"])}</b><br>{esc(r.get("title", ""))}</td>',
                         *cells, f'<td{span} class="ver">{verdict}</td>']
            rows.append(f"<tr>{''.join(cells)}</tr>")
        bodies.append(f"<tbody>{''.join(rows)}</tbody>")  # one <tbody> per check: a line between checks
    head = "".join(f"<th>{h}</th>" for h in ("Requirement", "Check", "Asked", "Found", "Where", "Verdict"))
    return f'<table class="pc-findings"><thead><tr>{head}</tr></thead>{"".join(bodies)}</table>'


def found_summary(r: dict) -> str:
    """The asks' values on one line, for the summary screen's outcome table."""
    return " · ".join(f"{f['ask']}: {f['value']}" for f in found_items(r))


# ---------- Tables in the package, one row per item (an asset register, a training log, a rule export) ----------

# Column titles for the catalog's table roles; any other role is humanized
ROLE_LABELS = {"eol_date": "End of life", "aoc_date": "AOC date", "rule_id": "Rule", "hire_date": "Hired",
               "annual_training_date": "Last training", "policy_ack_date": "Policy acknowledged",
               "support_status": "Support status", "compliance_status": "Compliance status"}


def role_label(role: str) -> str:
    return ROLE_LABELS.get(role, humanize(role))


def register_flags(table_id: str, findings: dict[str, dict]) -> dict[int, list[str]]:
    """Row number -> the checks that flagged it ("INV-02: end-of-life ... with no remediation plan"), from the table
    findings (components/table_rules.evaluate). flagged_rows has every row; older reviews only the first 25."""
    flags: dict[int, list[str]] = {}
    for pid, finding in findings.items():
        for t in finding.get("tables", []):
            if t["table_id"] != table_id:
                continue
            rows = t.get("flagged_rows") or [f["row_no"] for f in t.get("flagged", [])]
            for n in rows:
                flags.setdefault(n, []).append(f"{pid}: {finding['explain']}")
    return flags


def register_rows(table: dict, tmap: dict, roles: dict, flags: dict[int, list[str]],
                  all_columns: bool = False) -> list[dict]:
    """One dict per data row: the row number, the mapped columns titled by role (in the catalog's order), with
    all_columns the table's other columns under their own headers, and "Flagged by"."""
    from components import tables as tb  # pure Python (no Docling): fine for the UI container

    head = tb.headers(table, tmap["header_row"])
    cols = {role: i for role, i in tmap["columns"].items() if i is not None}
    order = [r for r in roles if r in cols] + [r for r in cols if r not in roles]
    titles = [role_label(r) for r in order]
    extra = []
    if all_columns:
        for i, h in enumerate(head):
            if i not in cols.values() and h.strip() and not h.strip().isdigit():
                title = h.strip()
                while title in titles:  # a client's header can repeat a role title
                    title += " "
                titles.append(title)
                extra.append((i, title))
    out = []
    for n, cells in tb.data_rows(table, tmap["header_row"]):
        cell = lambda i: cells[i] if i < len(cells) else ""  # noqa: E731
        row = {"Row": n} | {role_label(r): cell(cols[r]) for r in order} | {t: cell(i) for i, t in extra}
        row["Flagged by"] = "; ".join(flags.get(n, []))
        out.append(row)
    return out
