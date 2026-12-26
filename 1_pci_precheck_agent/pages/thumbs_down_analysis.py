"""Streamlit page: the daily thumbs-down analysis, with Approve / Reject for each recommended fix.

Streamlit shows every file in pages/ as an extra page in the sidebar of app.py.
Nothing the analysis recommends changes the agent until a person approves it here:
    add_correction          approved -> written to the corrections table (used in future prompts)
    add_training_pair       approved -> included in stage 2's training data (pg_records.feedback_rows)
    reword_retrieval_query  approved -> listed as a proposed edit to data/prechecks.yaml (edited by hand)
    change_pass_criteria    approved -> the same
An approved fix can then become a Jira ticket ("Create Jira ticket", components/jira.py).
"""

from datetime import date, timedelta

import streamlit as st

from ui.session import require_user

st.set_page_config(page_title="Thumbs-down analysis", page_icon="🔎", layout="wide")
user = require_user(local_only=True)  # first: the imports below need the database and the agent's code

from agent.thumbs_down_analysis import analyse_day  # noqa: E402
from components import jira, tracing  # noqa: E402
from components.html_reports import REPORTS_DIR  # noqa: E402
from storage import pg_records as records  # noqa: E402
from ui.components import CAUSES, page_header  # noqa: E402

page_header("Feedback analysis", "Every 👎 from a day, checked automatically: was it justified, why did the LLM "
            "answer that way, and what should change. Runs every morning for the day before (scheduler "
            "container); you can also run any day here.")

# All 👎 so far, by the cause the assessor gave (shown in the review app's sidebar before)
by_cause = records.thumbs_down_by_cause()
if by_cause:
    st.markdown("**All 👎 so far, by cause**")
    causes = list(CAUSES) + sorted(set(by_cause) - set(CAUSES))
    for col, cause in zip(st.columns(len(causes)), causes):
        col.metric(CAUSES.get(cause, cause), by_cause.get(cause, 0), border=True)

JUSTIFIED = {"yes": "🔴 justified", "partly": "🟠 partly justified", "no": "🟢 not justified",
             "unknown": "⚪ analysis failed"}
EFFECT = {"add_correction": "adds a correction used in future prompts for this precheck",
          "add_training_pair": "adds this case to stage 2 training data",
          "reword_retrieval_query": "a proposed edit to data/prechecks.yaml (edit by hand)",
          "change_pass_criteria": "a proposed edit to data/prechecks.yaml (edit by hand)",
          "improve_extraction": "a task for the document-reading pipeline",
          "no_action": "nothing to change"}

# ---------- run an analysis ----------
with st.expander("Run the analysis for a day"):
    day_to_run = st.date_input("Day", value=date.today() - timedelta(days=1))
    if st.button("Analyse this day's thumbs-down"):
        with st.spinner("Analysing (about a minute per 👎) ..."):
            result = analyse_day(day_to_run)
        st.success(f"{result['summary']['total']} analysed.")

# ---------- pick a day ----------
days = records.analysis_days()
if not days:
    st.info("No analyses yet. Run one above (scripts/seed_demo_downvotes.py creates demo 👎 to try it).")
    st.stop()
day = st.selectbox("Day", days, format_func=lambda d: d.strftime("%A %d %B %Y"))
analyses = records.thumbs_down_analyses(day)

cols = st.columns(4)
cols[0].metric("Thumbs-down", len(analyses), border=True)
for col, value in zip(cols[1:], ("yes", "partly", "no")):
    col.metric(JUSTIFIED[value], sum(a["justified"] == value for a in analyses), border=True)

report_file = REPORTS_DIR / f"{day}.html"
if report_file.exists():
    st.download_button("Download the HTML report", report_file.read_bytes(), file_name=report_file.name, mime="text/html")
analysis_url = tracing.session_url(f"thumbs-down-analysis-{day}")
if analysis_url:
    st.markdown(f"[The analysis runs in Langfuse]({analysis_url})")

# ---------- one card per 👎 ----------
for a in analyses:
    with st.container(border=True):
        left, right = st.columns([4, 1])
        left.markdown(f"**{a['precheck_id']}** · {a['file_name']}" + (" · _demo data_" if a["source"] == "demo" else ""))
        right.markdown(f"**{JUSTIFIED.get(a['justified'], a['justified'])}**")
        st.write(f"**Agent answered** {a['llm_verdict']}: {a['llm_reason']}")
        st.write(f"**Assessor said** {a['correct_verdict']} ({a['assessor_cause']}): {a['assessor_reason']}")
        st.write(f"**Root cause:** {a['root_cause'].replace('_', ' ')} · **confidence** {(a['confidence'] or 0):.0%}")
        st.write(f"**Why the LLM answered so:** {a['why_llm_answered']}")
        if a["evidence"]:
            st.markdown(f"> {a['evidence']}")
        st.write(f"**Recommended fix: {a['fix_type'].replace('_', ' ')}** ({EFFECT.get(a['fix_type'], '')}). {a['fix_details']}")
        if a["fix_proposed_text"]:
            st.code(a["fix_proposed_text"], language=None, wrap_lines=True)
        url = tracing.session_url(a["thread_id"])
        if url:
            st.caption(f"[The review's traces in Langfuse]({url})")

        # Role-aware approval (components/auth.py): an approved fix changes the agent (a correction in its
        # prompts, training data, a catalog edit), so only a lead assessor may approve or reject it
        if a["status"] == "proposed" and a["fix_type"] != "no_action" and not user.is_lead:
            st.caption("Waiting for a lead assessor to approve or reject this fix.")
        elif a["status"] == "proposed" and a["fix_type"] != "no_action":
            b1, b2, _ = st.columns([1, 1, 6])
            if b1.button("Approve", key=f"approve_{a['id']}", type="primary"):
                records.decide_thumbs_down_analysis(a["id"], approve=True, decided_by=f"{user.name} ({user.role})")
                st.rerun()
            if b2.button("Reject", key=f"reject_{a['id']}"):
                records.decide_thumbs_down_analysis(a["id"], approve=False, decided_by=f"{user.name} ({user.role})")
                st.rerun()
        elif a["status"] != "proposed":
            st.caption(f"Fix {a['status']} by {a['decided_by']} on {a['decided_at']:%Y-%m-%d %H:%M}")

        # Approved fixes become Jira tickets (the same code as the MCP tool create_jira_ticket)
        if a["status"] == "approved" and a["fix_type"] != "no_action":
            if a.get("jira_key"):
                st.markdown(f"🎫 Jira ticket: [{a['jira_key']}]({a['jira_url']})")
            elif not user.is_lead:
                st.caption("A lead assessor can create the Jira ticket for this fix.")
            elif st.button("Create Jira ticket", key=f"jira_{a['id']}"):
                try:
                    ticket = jira.create_ticket_for_analysis(a["id"])
                except jira.TicketError as e:
                    st.error(str(e))
                else:
                    if ticket["status"] == "dry_run":
                        st.info(f"Dry run (no Jira settings in .env): would create \"{ticket['summary']}\"")
                    else:
                        st.rerun()

# ---------- the playbook as a wiki: edits the analysis proposed for this day (agent/playbook_wiki.py) ----------
from agent import playbook_wiki  # noqa: E402

edits = records.playbook_edits(day)
if edits:
    st.subheader("Proposed playbook edits")
    st.caption("From this day's justified 👎: new failure patterns, or additions to known ones. An approved edit is "
               "added to data/playbook_learned.yaml and becomes searchable at once; the hand-written playbook is "
               "never changed. Verdict prompts don't read these pages.")
for e in edits:
    p = e["proposal"]
    with st.container(border=True):
        what = f"adds to **{p['extends']}**" if p.get("extends") else "**new pattern**"
        st.markdown(f"{what}: **{p['name']}** · root cause {p['root_cause'].replace('_', ' ')} · "
                    f"fix type {p['fix_type'].replace('_', ' ')}")
        st.write(f"**Symptoms:** {p['symptoms']}")
        st.write(f"**How to confirm:** {p['how_to_confirm']}")
        st.write(f"**Fix:** {p['fix']}")
        st.caption(f"Why: {p['why']}" + (f" · from 👎 {', '.join(map(str, p['feedback_ids']))}" if p.get("feedback_ids") else ""))
        if e["status"] != "proposed":
            st.caption(f"{e['status'].capitalize()} by {e['decided_by']} on {e['decided_at']:%Y-%m-%d %H:%M}"
                       + (f" · {e['applied_id']}" if e["applied_id"] else ""))
        elif not user.is_lead:
            st.caption("Waiting for a lead assessor to approve or reject this edit.")
        else:
            b1, b2, _ = st.columns([1, 1, 4])
            for button, approve in ((b1, True), (b2, False)):
                if button.button("Approve" if approve else "Reject", key=f"pb_{'ok' if approve else 'no'}_{e['id']}",
                                 type="primary" if approve else "secondary"):
                    playbook_wiki.decide(e["id"], approve, user)
                    st.rerun()
