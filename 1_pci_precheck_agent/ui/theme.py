"""The styles a Streamlit theme can't express (.streamlit/config.toml holds the colours and shapes).

Every rule targets a stable hook: a data-testid, or the `st-key-<key>` class that Streamlit puts on a widget
or container created with key=... . Never the nesting of Streamlit's own <div>s: that changes between
versions, and a rule written for one version silently stops matching in the next.
"""

import streamlit as st

FAIL, INSUFFICIENT, PASS = "#C62828", "#B26A00", "#2E7D32"
MUTED, BORDER, SOFT = "#64748B", "#E2E8F0", "#F8FAFC"

CSS = f"""
<style>
/* Page width and spacing */
[data-testid="stMainBlockContainer"] {{ padding-top: 2.2rem; max-width: 1280px; }}

/* Page header (ui.components.page_header) */
.pc-header h1 {{ font-size: 1.65rem; margin: 0; padding: 0; }}
.pc-header p {{ color: {MUTED}; margin: .25rem 0 0 0; font-size: .95rem; }}

/* A check card's coloured left edge, by verdict: st.container(key="card_<verdict>_<id>") */
[class*="st-key-card_fail_"] {{ border-left: 4px solid {FAIL} !important; }}
[class*="st-key-card_insufficient_"] {{ border-left: 4px solid {INSUFFICIENT} !important; }}
[class*="st-key-card_pass_"] {{ border-left: 4px solid {PASS} !important; }}

/* Verdict and status counts: st.container(key="kpi_<name>") around an st.metric */
.st-key-kpi_fail [data-testid="stMetricValue"] {{ color: {FAIL}; }}
.st-key-kpi_insufficient [data-testid="stMetricValue"] {{ color: {INSUFFICIENT}; }}
.st-key-kpi_pass [data-testid="stMetricValue"] {{ color: {PASS}; }}

/* Evidence quotes: markdown blockquotes in the main area */
[data-testid="stMain"] [data-testid="stMarkdownContainer"] blockquote {{
    border-left: 3px solid #94A3B8; background: {SOFT}; margin: .25rem 0;
    padding: .5rem .85rem; border-radius: 6px; color: #334155;
}}

/* Document facts (ui.components.kv_grid): wrap long values instead of cutting them off */
.pc-facts {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: .75rem 1.5rem;
             padding: .25rem 0 .5rem 0; }}
.pc-fact .k {{ font-size: .72rem; color: {MUTED}; text-transform: uppercase; letter-spacing: .05em; }}
.pc-fact .v {{ font-size: .98rem; font-weight: 600; overflow-wrap: anywhere; }}

/* Progress through a review (ui.components.stepper) */
.pc-steps {{ display: flex; align-items: center; gap: .5rem; margin: .4rem 0 1rem 0; flex-wrap: wrap; }}
.pc-step {{ display: flex; align-items: center; gap: .45rem; font-size: .88rem; color: {MUTED}; }}
.pc-step .dot {{ width: 1.5rem; height: 1.5rem; border-radius: 50%; display: inline-flex; align-items: center;
                 justify-content: center; font-size: .78rem; font-weight: 700; border: 2px solid {BORDER};
                 background: #fff; color: {MUTED}; }}
.pc-step.done .dot {{ background: {PASS}; border-color: {PASS}; color: #fff; }}
.pc-step.current {{ color: #1E293B; font-weight: 600; }}
.pc-step.current .dot {{ border-color: #1F4E79; background: #1F4E79; color: #fff; }}
.pc-step.skipped {{ text-decoration: line-through; }}
.pc-line {{ flex: 0 0 2rem; height: 2px; background: {BORDER}; }}
.pc-line.done {{ background: {PASS}; }}

/* Small print at the bottom of a page */
.pc-footer {{ color: {MUTED}; font-size: .78rem; margin-top: 2.5rem; border-top: 1px solid {BORDER};
              padding-top: .6rem; }}
</style>
"""


def inject_css() -> None:
    # st.markdown, not st.html: st.html sanitises its content and drops a <style> block. The CSS is our own
    # constant, never user or document text, so allowing HTML here is safe.
    st.markdown(CSS, unsafe_allow_html=True)
