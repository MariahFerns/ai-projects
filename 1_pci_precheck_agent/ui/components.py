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
