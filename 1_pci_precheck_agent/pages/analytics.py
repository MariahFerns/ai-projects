"""Streamlit page: ask questions about the reviews in plain words, get a table and a chart, pin charts to a
dashboard, download results (CSV, Excel), and get insights in plain words that can be saved and found again.

The LLM writes the SQL (agent/analytics.py). It's checked (one SELECT, analytics views only, no system
functions, a row limit) and run as the read-only analytics_reader user, which can see only the analytics
views: verdicts and metadata, never evidence text, assessor feedback or internal tables. It sees only the
clients the signed-in user is assigned to (all for a lead): Postgres row-level security, not the prompt.
Pinned charts store the checked SQL; the dashboard re-runs it through the same check, so it's always current.

Insights (✨): the LLM says what the result shows; code checks every number in it against the data, and
findings whose numbers can't be derived are shown apart as "not verified". 💾 saves an insight with its data
(table analytics_insights) and embeds its text, so a later question worded differently finds it under
"Earlier insights on this", and the new insight can compare with those dated, saved numbers.
"""

import streamlit as st

from ui.session import require_user

st.set_page_config(page_title="Analytics", page_icon="📊", layout="wide")
user = require_user(local_only=True)  # first: the imports below need the database and the agent's code

import pandas as pd  # noqa: E402
import plotly.express as px  # noqa: E402
import psycopg  # noqa: E402

from agent import analytics  # noqa: E402
from components import exports  # noqa: E402
from components.auth import analytics_scope, covers, scope_to_list  # noqa: E402
from storage import pg_records as records  # noqa: E402
from ui.components import page_header  # noqa: E402

# The clients this user may see: Postgres returns only their rows (row-level security, docker/analytics.sql)
scope = analytics_scope(user)
over = ("every client" if scope is None
        else f"your clients only: {', '.join(sorted(scope))}" if scope else "no clients (none assigned to you)")
page_header("Analytics", "Ask about the reviews in plain words. The SQL is written by the LLM, checked, and run "
                         f"read-only on the analytics views (verdicts and metadata only), over {over}.")

EXAMPLES = ["How many reviews are there per document type?",
            "Which 5 prechecks fail most often?",
            "Share of final verdicts for incident response plans",
            "Verdict agreement of evaluation runs over time"]
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def draw(rows: list, columns: list, chart: dict, key: str) -> None:
    """A Plotly chart from the LLM's chart spec, or the table when the spec doesn't fit the result."""
    df = pd.DataFrame(rows, columns=columns)
    kind, x, y, color = chart.get("type"), chart.get("x"), chart.get("y"), chart.get("color")
    usable = x in df.columns and y in df.columns and (color is None or color in df.columns)
    if df.empty:
        st.info("No rows.")
        return
    if kind == "table" or not usable:
        st.dataframe(df, width="stretch", hide_index=True)
        return
    title = chart.get("title")
    if kind == "pie":
        fig = px.pie(df, names=x, values=y, title=title)
    elif kind == "line":
        fig = px.line(df, x=x, y=y, color=color, title=title, markers=True)
    else:
        fig = px.bar(df, x=x, y=y, color=color, title=title)
    st.plotly_chart(fig, width="stretch", key=key)


def downloads(slots, title: str, question: str, data: dict, key: str, insights: dict | None = None) -> None:
    """⬇ CSV and ⬇ Excel for one result into two slots (columns), the Excel file with an About sheet and the
    insights if any."""
    stem = exports.file_stem(title)
    left, right = slots
    left.download_button("⬇ CSV", exports.to_csv(data["columns"], data["rows"]), f"{stem}.csv", "text/csv",
                         key=f"csv_{key}", on_click="ignore", width="stretch")
    workbook = exports.to_excel([{"name": title, "columns": data["columns"], "rows": data["rows"]}],
                                [{"question": question, "sql": data["sql"], "rows": len(data["rows"])}], insights)
    right.download_button("⬇ Excel", workbook, f"{stem}.xlsx", XLSX, key=f"xlsx_{key}", on_click="ignore",
                          width="stretch")


def show_insights(report: dict) -> None:
    verified = [f for f in report["findings"] if f["verified"]]
    unverified = [f for f in report["findings"] if not f["verified"]]
    st.markdown(f"**✨ {report['headline']}**")
    if report.get("compared_with"):
        st.caption("Compared with the insights saved on " + ", ".join(c["date"] for c in report["compared_with"]))
    st.markdown("\n".join(f"- {f['statement']}" for f in verified) or "_No finding passed the number check._")
    for caveat in report.get("caveats", []):
        st.caption(f"⚠ {caveat}")
    if unverified:
        with st.expander(f"Not verified ({len(unverified)}): a number couldn't be checked against the data"):
            for f in unverified:
                st.markdown(f"- {f['statement']}  \n  _unchecked: {', '.join(f['unchecked'])}_")


def set_result(result: dict) -> None:
    """A new answer on the card: clear the old insights, look up saved insights on similar questions."""
    st.session_state.analytics_result = result
    st.session_state.pop("analytics_insights", None)
    st.session_state.pop("analytics_saved", None)
    try:
        st.session_state.analytics_earlier = analytics.earlier_insights(result["question"], scope=scope)
    except Exception:  # noqa: BLE001  (a nice-to-have: the answer is still shown without it)
        st.session_state.analytics_earlier = []


# ---------- ask ----------
st.caption("Try one of these, or type your own question below.")
cols = st.columns(len(EXAMPLES))
for col, example in zip(cols, EXAMPLES):
    if col.button(example, width="stretch", icon=":material/query_stats:"):
        st.session_state.analytics_question = example
question = st.chat_input("e.g. Which checks fail most often for security awareness training?")
question = question or st.session_state.pop("analytics_question", None)

if question:
    with st.spinner("Writing and running the query ..."):
        try:
            set_result(analytics.answer(question, scope=scope))
        except (ValueError, psycopg.Error) as e:
            st.session_state.pop("analytics_result", None)
            st.error(f"Couldn't answer that: {e}")

result = st.session_state.get("analytics_result")
if result:
    title = result["chart"].get("title") or result["question"]
    with st.container(border=True):
        st.markdown(f"**{result['question']}**")
        st.write(result["explanation"])
        draw(result["rows"], result["columns"], result["chart"], key="answer_chart")
        with st.expander(f"Data ({len(result['rows'])} rows) and SQL"):
            st.dataframe(pd.DataFrame(result["rows"], columns=result["columns"]), width="stretch",
                         hide_index=True)
            st.code(result["sql"], language="sql", wrap_lines=True)

        report = st.session_state.get("analytics_insights")
        pin, ask, csv_slot, xlsx_slot = st.columns(4)
        if pin.button("📌 Pin to dashboard", type="primary", width="stretch"):
            records.pin_chart(title, result["question"], result["sql"], result["chart"], scope_to_list(scope))
            st.toast("Pinned")
        if ask.button("✨ Insights", width="stretch", disabled=not result["rows"],
                      help="What the result shows, in plain words. Every number is checked against the data."):
            with st.spinner("Reading the result ..."):
                try:
                    report = analytics.insights(result, st.session_state.get("analytics_earlier"))
                    st.session_state.analytics_insights = report
                except Exception as e:  # noqa: BLE001  (LLM unavailable: the rest of the page still works)
                    st.error(f"Couldn't write insights: {type(e).__name__}: {e}")
        downloads((csv_slot, xlsx_slot), title, result["question"], result, "answer", report)

        if report:
            st.divider()
            show_insights(report)
            saved = st.session_state.get("analytics_saved")
            if st.button("💾 Saved" if saved else "💾 Save insight", disabled=bool(saved),
                         help="Stores it with today's data, so similar questions find it later"):
                st.session_state.analytics_saved = analytics.save_insight(result, {**report, "chart": result["chart"]},
                                                                      scope=scope)
                st.toast("Insight saved")
                st.rerun()

    earlier = st.session_state.get("analytics_earlier") or []
    if earlier:
        st.markdown("**Earlier insights on this**")
        for e in earlier:
            r = e["report"]
            with st.expander(f"📅 {e['created_at']:%Y-%m-%d} · {r['headline']} (match {e['score']:.2f})"):
                show_insights(r)
                st.caption(f"Asked: {e['question']}")
                rerun, delete = st.columns(2)
                if rerun.button("Re-run with today's data", key=f"rerun_{e['id']}", width="stretch"):
                    try:
                        data = analytics.run_sql(e["sql"], scope=scope)  # re-checked and re-run read-only
                        set_result({"question": e["question"], **data,
                                    "chart": r.get("chart") or {"type": "table", "title": e["question"]},
                                    "explanation": f"The query of the insight saved on {e['created_at']:%Y-%m-%d}, "
                                                   "run on today's data."})
                        st.rerun()
                    except (ValueError, psycopg.Error) as err:
                        st.error(f"Couldn't re-run it: {err}")
                if delete.button("Delete", key=f"delete_{e['id']}", width="stretch"):
                    analytics.delete_insight(e["id"], scope=scope)
                    st.session_state.analytics_earlier = [x for x in earlier if x["id"] != e["id"]]
                    st.rerun()

# ---------- dashboard ----------
st.subheader("Dashboard")
# Only pins made with clients this user covers; each one re-runs over the viewer's own scope anyway
charts = [c for c in records.dashboard_charts() if covers(scope, c.get("scope"))]
if not charts:
    st.caption("Pinned charts appear here, refreshed every time the page loads.")
whole_dashboard = st.container()  # filled after the charts have run (it needs their data)
sheets, about = [], []
grid = st.columns(2)
for i, c in enumerate(charts):
    with grid[i % 2].container(border=True):
        try:
            data = analytics.run_sql(c["sql"], scope=scope)  # re-checked and re-run read-only: always current
            draw(data["rows"], data["columns"], c["chart"], key=f"pinned_{c['id']}")
            sheets.append({"name": c["title"], "columns": data["columns"], "rows": data["rows"]})
            about.append({"question": c["question"], "sql": data["sql"], "rows": len(data["rows"])})
        except (ValueError, psycopg.Error) as e:
            data = None
            st.error(f"{c['title']}: {e}")
        st.caption(c["question"])
        buttons = st.columns(3)
        if data:
            downloads(buttons[:2], c["title"], c["question"], data, f"pinned_{c['id']}")
        if buttons[2].button("Remove", key=f"unpin_{c['id']}", width="stretch"):
            records.unpin_chart(c["id"])
            st.rerun()
if sheets:
    whole_dashboard.download_button("⬇ Dashboard (Excel, one sheet per chart)", exports.to_excel(sheets, about),
                                    f"{exports.file_stem('dashboard')}.xlsx", XLSX, on_click="ignore")
