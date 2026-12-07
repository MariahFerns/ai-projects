"""Streamlit human-in-the-loop UI.   streamlit run app.py"""

from __future__ import annotations

import pandas as pd
import streamlit as st
from langgraph.types import Command

import config
from graph import STAGE_ORDER, build_graph, pending_review, thread_config

STAGE_TITLES = {
    "spike": "1 · Spike analysis",
    "test_cases": "2 · Test cases",
    "scripts": "3 · Automation scripts",
    "report": "4 · Execution report",
}

st.set_page_config(page_title="QA Agent Pipeline", layout="wide")


@st.cache_resource
def get_graph():
    return build_graph()


graph = get_graph()


def advance(value) -> None:
    """Start or resume the graph; it runs until the next review interrupt (or the end)."""
    cfg = thread_config(st.session_state.jira_key)
    with st.spinner("Agents working… (this can take a minute)"):
        try:
            graph.invoke(value, cfg)
            st.session_state.pop("error", None)
        except Exception as exc:  # shown in the UI with a Retry button; the checkpoint keeps prior progress
            st.session_state.error = f"{type(exc).__name__}: {exc}"
    st.rerun()


# ---------------- Sidebar: start / resume ----------------
with st.sidebar:
    st.header("Run")
    key = st.text_input("JIRA key", value=st.session_state.get("jira_key", ""), placeholder="PROJ-123").strip().upper()
    with st.expander("No JIRA access? Paste the feature"):
        manual_summary = st.text_input("Summary")
        manual_desc = st.text_area("Description", height=120)
        manual_ac = st.text_area("Acceptance criteria", height=100)
    run_mode = st.radio("Execute tests", ["local", "jenkins"], horizontal=True)
    push = st.checkbox("Push branch to GitHub", value=run_mode == "jenkins")
    post_to_jira = st.checkbox("Post final report to JIRA", value=False)

    c1, c2 = st.columns(2)
    if c1.button("Start / Resume", type="primary", disabled=not key):
        st.session_state.jira_key = key
        if not graph.get_state(thread_config(key)).values:
            initial = {"jira_key": key, "run_mode": run_mode, "push": push, "post_to_jira": post_to_jira}
            if manual_summary:
                initial["feature"] = {"key": key, "summary": manual_summary, "description": manual_desc,
                                      "acceptance_criteria": manual_ac}
            advance(initial)
        st.rerun()
    if c2.button("Restart", disabled=not key, help="Discard this ticket's saved run"):
        graph.checkpointer.delete_thread(key)
        st.session_state.jira_key = key
        st.session_state.pop("error", None)
        st.rerun()
    st.caption(f"Model: `{config.GROQ_MODEL}`")

if not st.session_state.get("jira_key"):
    st.title("QA Agent Pipeline")
    st.write("Spike → Test cases → Automation → Execution, with your approval at every stage. "
             "Enter a JIRA key in the sidebar to start or resume a run.")
    st.stop()

jira_key = st.session_state.jira_key
cfg = thread_config(jira_key)
snapshot = graph.get_state(cfg)
payload = pending_review(graph, jira_key)
done = bool(snapshot.values) and not snapshot.next

# ---------------- Progress ----------------
st.title(f"{jira_key} · {snapshot.values.get('feature', {}).get('summary', '')}")
current = payload["stage"] if payload else None
cols = st.columns(len(STAGE_ORDER))
for col, stage in zip(cols, STAGE_ORDER):
    if done or (current and STAGE_ORDER.index(stage) < STAGE_ORDER.index(current)):
        col.success(STAGE_TITLES[stage], icon="✅")
    elif stage == current:
        col.warning(STAGE_TITLES[stage] + " — awaiting review", icon="👀")
    else:
        col.info(STAGE_TITLES[stage], icon="⏳")

if st.session_state.get("error"):
    st.error(st.session_state.error)
    if st.button("Retry failed step"):
        advance(None)  # resumes from the last checkpoint

if done:
    st.success("Pipeline complete.")
    st.markdown(snapshot.values.get("report", ""))
    st.caption(f"All outputs: {config.OUTPUTS_DIR / jira_key}")
    st.stop()

if not payload:
    if snapshot.next and not st.session_state.get("error"):
        st.info(f"Run is paused before: {', '.join(snapshot.next)}")
        if st.button("Continue"):
            advance(None)
    st.stop()

# ---------------- Review panel ----------------
stage = payload["stage"]
wkey = f"{jira_key}-{stage}-{payload['attempt']}"  # fresh widgets after each regeneration
content = payload["content"]
extra = payload["extra"]
st.subheader(f"Review: {STAGE_TITLES[stage]}  (attempt {payload['attempt']})")

edited = content
if stage == "spike":
    preview, edit = st.tabs(["Preview", "Edit"])
    with edit:
        edited = st.text_area("Spike (Markdown)", content, height=500, key=f"{wkey}-text")
    with preview:
        st.markdown(edited)

elif stage == "test_cases":
    df = st.data_editor(pd.DataFrame(content), num_rows="dynamic", use_container_width=True,
                        key=f"{wkey}-table", column_config={
                            "steps": st.column_config.TextColumn(width="large"),
                            "expected": st.column_config.TextColumn(width="medium")})
    edited = df.fillna("").to_dict(orient="records")
    st.caption(f"{len(edited)} test cases · edit cells directly, add or delete rows")

elif stage == "scripts":
    valid = (extra.get("validation") or "").startswith("PASSED")
    (st.success if valid else st.error)("Validation (py_compile + pytest --collect-only): "
                                        + ("passed" if valid else "failed"))
    with st.expander("Validation output", expanded=not valid):
        st.code(extra.get("validation") or "", language="text")
    if extra.get("script_notes"):
        st.info(extra["script_notes"])
    st.caption(f"Files are already written to branch `qa-agent/{jira_key}` in {config.AUTOMATION_REPO_PATH}; "
               "you can also open them in your IDE (e.g. with Copilot) before approving.")
    edited = []
    tabs = st.tabs([f["path"] for f in content] or ["(no files)"])
    for tab, f in zip(tabs, content):
        with tab:
            text = st.text_area("Content", f["content"], height=450, key=f"{wkey}-{f['path']}",
                                label_visibility="collapsed")
            edited.append({"path": f["path"], "content": text})

elif stage == "report":
    ex = extra.get("execution") or {}
    m = st.columns(5)
    m[0].metric("Total", ex.get("total", 0))
    m[1].metric("Passed", ex.get("passed", 0))
    m[2].metric("Failed", ex.get("failed", 0))
    m[3].metric("Errors", ex.get("errors", 0))
    m[4].metric("Skipped", ex.get("skipped", 0))
    st.caption(" · ".join(x for x in [f"mode: {ex.get('mode', '')}", f"branch: {ex.get('branch', '')}",
                                      f"commit: {ex.get('commit', '')}", ex.get("build_url", ""),
                                      ex.get("html_report", "")] if x))
    if ex.get("cases"):
        st.dataframe(pd.DataFrame(ex["cases"])[["tc_id", "name", "status", "time_s"]], use_container_width=True)
    with st.expander("Console output"):
        st.code(ex.get("console_tail", ""), language="text")
    preview, edit = st.tabs(["Report", "Edit"])
    with edit:
        edited = st.text_area("Report (Markdown)", content, height=500, key=f"{wkey}-text")
    with preview:
        st.markdown(edited)

if payload["sources"]:
    with st.expander(f"Retrieved RAG context ({len(payload['sources'])} chunks)"):
        st.dataframe(pd.DataFrame(payload["sources"]), use_container_width=True)

# ---------------- Decision ----------------
st.divider()
changed = edited != content
a, r = st.columns(2)
with a:
    label = "Approve with my edits" if changed else "Approve"
    if stage == "scripts":
        label += " → commit & run tests"
    if st.button(label, type="primary", use_container_width=True):
        advance(Command(resume={"action": "edit", "content": edited} if changed else {"action": "approve"}))
with r:
    feedback = st.text_area("Reject: tell the agent what to change", key=f"{wkey}-feedback",
                            placeholder="e.g. Missing negative cases for expired coupons"
                            + ("; say 're-run' to execute the tests again" if stage == "report" else ""))
    out_of_retries = payload["retries_left"] == 0
    if out_of_retries:
        st.caption("Retry limit reached: edit the output above and approve.")
    if st.button("Reject & regenerate", use_container_width=True, disabled=not feedback.strip() or out_of_retries):
        advance(Command(resume={"action": "reject", "feedback": feedback.strip()}))
