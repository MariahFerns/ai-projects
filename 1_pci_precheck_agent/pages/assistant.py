"""Streamlit page: the assessor assistant. One question at a time, routed by a supervisor to one specialist
(agent/supervisor.py): a review's documents, the PCI DSS standard and how requirements connect (GraphRAG),
analytics, remediation guidance, a client readiness brief, or a Jira ticket for an approved fix (which waits
for a lead assessor's approval).

Works next to the agent and through the API (ui/backend.py): the backend decides which.
"""

import uuid

import streamlit as st

from ui import backend as ui_backend
from ui.backend import Forbidden
from ui.components import page_header
from ui.session import require_user

st.set_page_config(page_title="Assistant", page_icon="🧭", layout="wide")
user = require_user()
backend = ui_backend.get_backend(user, st.session_state.get("token", ""))
page_header("Assessor assistant", "Ask anything about reviews, PCI DSS, clients or fixes. Each question goes to one "
            "specialist; the route, the router's confidence and the sources are shown with every answer.")

EXAMPLES = ["Which requirements relate to 12.10.1?",
            "How should a client fix an outdated security policy?",
            "Which prechecks fail most often?",
            "Write a readiness brief for Bluepeak Payments"]

SPECIALIST = {"review": "📄 Review", "standard": "📘 PCI DSS + requirement graph", "analytics": "📊 Analytics",
              "remediation": "🛠 Remediation", "readiness": "🧭 Readiness brief", "jira_ticket": "🎫 Jira action",
              "out_of_scope": "🙅 Out of scope"}

if "assistant_session" not in st.session_state:
    st.session_state.assistant_session = uuid.uuid4().hex[:12]
    st.session_state.assistant_turns = []
session = st.session_state.assistant_session

with st.sidebar:
    st.divider()
    st.caption("**Conversation**")
    reviews ={r["thread_id"]: f"{r['file_name']} · {r['status']}" for r in backend.list_reviews()}
    review_id = st.selectbox("Review (for questions about one review)", [None, *reviews],
                             format_func=lambda k: "-" if k is None else reviews[k])
    if st.button("New conversation"):
        st.session_state.pop("assistant_session")
        st.rerun()


def show(turn: dict) -> None:
    out = turn["out"]
    with st.chat_message("user"):
        st.markdown(turn["question"])
    with st.chat_message("assistant"):
        route = out.get("route") or {}
        if route:
            conf = f"{route['confidence']:.2f}" if route.get("confidence") is not None else "-"
            st.caption(f"{SPECIALIST.get(route['intent'], route['intent'])} · routed by the "
                       f"{'trained router' if route['router'] == 'trained' else 'LLM'} (confidence {conf})")
        if out.get("refused"):
            st.warning(out["answer"])
        elif out.get("pending_action"):
            action = out["pending_action"]
            st.info(f"⏸ Waiting for a lead assessor to approve: **{action['action'].replace('_', ' ')}** "
                    f"({action['summary']})")
        else:
            st.markdown(out["answer"] or "")
        if out.get("table") and out["table"].get("rows"):
            st.dataframe([dict(zip(out["table"]["columns"], row)) for row in out["table"]["rows"]], hide_index=True)
        if out.get("sources"):
            st.caption("Sources: " + "; ".join(out["sources"][:8]))
        if out.get("redactions"):
            st.caption("🛡 Removed from this answer: " + "; ".join(out["redactions"]))


for turn in st.session_state.assistant_turns:
    show(turn)

pending = next((t["out"]["pending_action"] for t in reversed(st.session_state.assistant_turns[-1:])
                if t["out"].get("pending_action")), None)
if pending:
    if user.is_lead:
        a, b = st.columns(2)
        decision = True if a.button("Approve", type="primary") else False if b.button("Reject") else None
        if decision is not None:
            try:
                out = backend.assistant_decide(session, decision)
                st.session_state.assistant_turns.append({"question": "Approved" if decision else "Rejected", "out": out})
                st.rerun()
            except Forbidden as e:
                st.error(str(e))
    else:
        st.caption("A lead assessor has to approve this. Ask them to open this conversation, or start a new one.")

example = None
if not st.session_state.assistant_turns:  # empty conversation: offer a few starting points
    with st.container(border=True):
        st.markdown("**Start with an example**, or type your own question below.")
        cols = st.columns(len(EXAMPLES))
        for col, text in zip(cols, EXAMPLES):
            if col.button(text, width="stretch", icon=":material/chat_bubble:"):
                example = text

question = st.chat_input("e.g. Which requirements relate to 12.10.1?", disabled=bool(pending)) or example
if question:
    with st.spinner("Routing and answering ..."):
        try:
            out = backend.assistant_ask(question, session, review_id)
        except Exception as e:  # noqa: BLE001
            out = {"answer": f"Couldn't answer: {e}", "refused": True}
    st.session_state.assistant_turns.append({"question": question, "out": out})
    st.rerun()
