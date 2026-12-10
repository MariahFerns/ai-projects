"""Streamlit review UI.

    .venv\\Scripts\\streamlit run app.py

Upload -> (confirm document type if the agent is unsure) -> results per precheck -> 👍/👎 -> summary
-> client report (written, checked and revised by the agent).
The graph state lives in Postgres per thread_id, so a review can be reopened from the sidebar and
continued, even after Streamlit restarts. Every view is drawn from the review's saved state
(agent/review_service.review_state), read directly or through the review API (ui/backend.py).
Users sign in with a token; their role decides what they may approve (components/auth.py).

The app doesn't run reviews itself: each step (the start, and each answer to a pause) is put on a Redis
queue and run by a worker container (agent/review_jobs.py), so many users can start reviews without
slowing each other down. While a step is queued or running, the page shows its status and refreshes.
    docker compose up -d redis && docker compose --profile worker up -d     (or REVIEW_QUEUE=inline)

How Streamlit works: the WHOLE script runs again from top to bottom on every click. So the app keeps
no state of its own; it asks the graph "where is this review now?" (get_state) and draws the matching
screen. The only thing remembered between reruns is st.session_state.thread_id (which review is open).

Layout of this file: setup -> sidebar -> upload screen -> load the review's state -> view functions
-> the router at the bottom that picks which view to draw.
"""

import os
from datetime import datetime, timezone

import streamlit as st

from components import html_reports
from components.auth import AuthError, User
from config import REVIEW_QUEUE
from ui import backend as ui_backend
from ui.backend import Busy, Forbidden, parse_time

st.set_page_config(page_title="PCI DSS Evidence Precheck", page_icon="🛡️", layout="wide")


# ---------- Sign-in (components/auth.py) ----------
# Each user signs in with their app token (scripts/mcp_tokens.py issue <name> --for app --role assessor|lead);
# in a company this would be the identity provider's login (SSO). The role decides what the user may approve.
# APP_AUTH=off skips sign-in for a quick local try-out (everyone is a lead then; never in a shared setup).
def signed_in_user() -> User | None:
    if os.getenv("APP_AUTH", "on").lower() == "off":
        st.session_state.token = ""
        return User("local user", "lead_assessor")
    if "user" in st.session_state:
        return st.session_state.user
    st.title("PCI DSS evidence precheck")
    with st.form("sign_in"):
        token = st.text_input("Access token", type="password",
                              help="Issued by an administrator: scripts\\mcp_tokens.py issue <you> --for app --role assessor")
        if st.form_submit_button("Sign in", type="primary"):
            try:
                st.session_state.user = ui_backend.sign_in(token)
                st.session_state.token = token.strip()
                st.rerun()
            except (AuthError, Exception) as exc:  # noqa: BLE001  (invalid token, or the API unreachable)
                st.error(f"Couldn't sign in: {exc}")
    return None


user = signed_in_user()
if user is None:
    st.stop()
backend = ui_backend.get_backend(user, st.session_state.get("token", ""))

# Labels for the UI
VERDICTS = {"pass": "✅ pass", "fail": "❌ fail", "insufficient": "⚠️ insufficient"}
# The causes an assessor can give for a 👎. The keys are stored in Postgres; stage 2 uses "wrong_chunks"
CAUSES = {
    "wrong_chunks": "Wrong passages retrieved",
    "wrong_judgement": "Right passages, wrong judgement",
    "bad_text": "Text was extracted badly",
    "unclear_check": "The precheck itself is unclear",
}


def run(action, *args) -> None:
    """Queues one review step through the backend (ui/backend.py), e.g. run(backend.resume, thread_id, answer).
    A worker runs it until the next interrupt or the end; meanwhile the page shows the job's status
    (show_job_status) and redraws itself when it's done. With REVIEW_QUEUE=inline it runs right here."""
    try:
        with st.spinner("Working ..." if REVIEW_QUEUE == "inline" else "Queuing ..."):
            result = action(*args)
    except Busy:
        st.warning("This review is already queued or running.")
        return
    except Forbidden as e:
        st.error(str(e))
        return
    except Exception as e:  # noqa: BLE001  (Redis or the API down: say so instead of a stack trace)
        st.error(f"Couldn't queue the review ({type(e).__name__}). Is Redis running? "
                 "`docker compose up -d redis`, and a worker: `docker compose --profile worker up -d`")
        return
    if isinstance(result, dict) and result.get("status") == "awaiting_lead":
        st.session_state.flash = (f"Saved. Turning a fail into a pass ({', '.join(result['needs_lead'])}) needs a "
                                  "lead assessor: the review waits for their approval.")
    st.rerun()


# ---------- Sidebar ----------

with st.sidebar:
    st.caption(f"Signed in as **{user.name}** ({user.role.replace('_', ' ')})"
               + (" · via the API" if ui_backend.api_url() else ""))
    if st.button("Sign out", use_container_width=True):
        for key in ("user", "token", "thread_id"):
            st.session_state.pop(key, None)
        st.rerun()
    if st.button("➕ New review", use_container_width=True):
        st.session_state.pop("thread_id", None)  # no open review -> the upload screen
        st.rerun()
    st.subheader("Past reviews")
    for r in backend.list_reviews():  # from the Postgres `runs` table; clicking one reopens that review
        if st.button(f"{r['file_name']} · {r['status']}", key=r["thread_id"], use_container_width=True):
            st.session_state.thread_id = r["thread_id"]
            st.rerun()
    st.subheader("👎 by cause")
    counts = backend.thumbs_down()
    if counts:
        for cause, n in counts.items():
            st.write(f"{CAUSES.get(cause, cause)}: **{n}**")
    else:
        st.caption("No 👎 yet")

st.title("PCI DSS evidence precheck")
st.caption("Checks an evidence document against prechecks before an assessor reviews it. "
           "Demo with synthetic documents; not affiliated with any assessment firm or the PCI SSC.")

# ---------- New review ----------

# No review open -> show the uploader. st.stop() at the end means nothing below it is drawn.
thread_id = st.session_state.get("thread_id")
if not thread_id:
    # accept_multiple_files: one review can cover an evidence package (e.g. a policy + its signed approval page)
    # Images (screenshots of firewall rules, photos of a signed page) are read with OCR, like a scanned PDF;
    # spreadsheets (an Excel register, a CSV export) are read cell by cell and their rows checked by code
    uploads = st.file_uploader("Evidence documents (PDF, DOCX, PNG/JPG screenshots and photos, or XLSX/CSV exports). Add every file "
                               "that belongs to this submission; each precheck searches all of them.",
                               type=["pdf", "docx", "png", "jpg", "jpeg", "xlsx", "csv"], accept_multiple_files=True)
    images = [u for u in uploads or [] if u.name.lower().endswith((".png", ".jpg", ".jpeg"))]
    if images:  # a quick look at the pictures, so the uploader can see they're the right ones
        st.image([u.getvalue() for u in images], caption=[u.name for u in images], width=180)
    if uploads and st.button("Run prechecks", type="primary"):
        # agent/review_service.start_review saves the files, records the run and queues the first step
        # (a worker runs the graph until the first pause, or the end)
        try:
            st.session_state.thread_id = backend.start_review([(u.name, u.getvalue()) for u in uploads])
            st.rerun()
        except Exception as e:  # noqa: BLE001  (Redis or the API down)
            st.error(f"Couldn't start the review ({type(e).__name__}: {e}). Is Redis running, and a worker?")
    st.stop()


# A step of this review is queued, running or failed: show that instead of the review screen.
# st.fragment(run_every=...) reruns only this function every 3 seconds; when the job is done it reruns
# the whole page, which then draws the review from get_state as usual.
@st.fragment(run_every="3s")
def show_job_status(thread_id: str) -> None:
    job = backend.job(thread_id)
    if job is None:  # finished: draw the review
        st.rerun()
    if job["status"] == "queued":
        place = (job["position"] or 0) + 1  # RQ counts from 0 = next to be picked up
        st.info(f"⏳ Queued: number {place} in line, waiting for a free worker. This page updates by itself; "
                "you can close it and come back.")
    elif job["status"] == "started":
        since = parse_time(job["started_at"])
        minutes = int((datetime.now(timezone.utc) - since.replace(tzinfo=since.tzinfo or timezone.utc))
                      .total_seconds() // 60) if since else 0
        attempt = f" (attempt {job['attempt']} of {job['max_attempts']})" if job["attempt"] > 1 else ""
        st.info(f"⚙️ Running{attempt}: started {minutes} min ago. Reading the documents and running the checks "
                "takes a few minutes; this page updates by itself.")
    elif job["status"] == "retrying":  # an attempt failed; the next one comes by itself
        wait = f"next try in {job['next_try_in']} s" if job["next_try_in"] else "trying again now"
        st.warning(f"🔁 Retrying automatically (attempt {job['attempt']} of {job['max_attempts']}, {wait}) "
                   f"after an error: {job['error']}. It continues from the last saved step; nothing to do.")
    else:  # failed: retries used up, or an error that won't fix itself
        st.error(f"This review step failed: {job['error']}")
        if job["permanent"]:
            st.caption("This kind of error won't fix itself (e.g. a missing or unreadable file), so it wasn't "
                       "retried automatically.")
        else:
            st.caption(f"Tried {job['attempts']} time(s) automatically.")
        if st.button("Retry", type="primary"):
            backend.retry(thread_id)  # continues from the last saved step, with the automatic retries again
            st.rerun()


# A review is open: ask where it is (agent/review_service.review_state, directly or through the API).
#   values  = the saved state (chunks, results, summary, report, ...)
#   pending = the payloads of any interrupt the graph is waiting at (empty if it's running or finished)
#   job     = its queued or running step, if any
state = backend.state(thread_id)
values, pending = state["values"], state["pending"]
if state["job"] is not None:
    st.subheader(state["file_name"])
    show_job_status(thread_id)
    st.stop()
st.subheader(state["file_name"])
if "flash" in st.session_state:
    st.info(st.session_state.pop("flash"))


# ---------- Views ----------
# Each function draws one screen. Buttons queue the answer with run(backend.resume, thread_id, answer).

def show_metadata(classification: dict) -> None:
    cols = st.columns(5)
    for col, (label, key) in zip(cols, [("Type", "doc_type"), ("Organisation", "organisation"),
                                        ("Date", "document_date"), ("Version", "version"), ("Approver", "approver")]):
        col.metric(label, classification.get(key) or "-")


def show_documents(documents: list[dict]) -> None:
    """The files of the package, each with the type the agent detected for it."""
    if len(documents) < 2:
        return
    st.caption("Evidence package. The package type comes from the main file; the others are supporting evidence.")
    st.dataframe([{
        "File": d["file_name"],
        "Detected type": d.get("classification", {}).get("doc_type", "no text"),
        "Confidence": f"{d['classification']['confidence']:.0%}" if d.get("classification") else "-",
        "Chunks": d["n_chunks"],
    } for d in documents], use_container_width=True, hide_index=True)


SIGNATURE = {"handwritten": "✍️ handwritten signature seen", "typed_only": "⚠ name typed, no handwritten signature",
             "none": "⚠ signature line empty", "not_applicable": "not a signed document"}


def show_visual_findings(findings: list[dict]) -> None:
    """The vision step (components/vision.py): what a vision model saw in each picture after OCR.
    Context for the assessor, not evidence: the verdicts' quotes come from the OCR text."""
    if not findings:
        return
    with st.expander(f"🖼 Pictures: what the vision model saw ({len(findings)} image(s)), context only, not evidence"):
        for v in findings:
            if not v.get("sent"):
                st.write(f"**{v['file_name']}**: not sent to the vision model ({v['skipped']}). Judged on its OCR text only.")
                continue
            st.write(f"**{v['file_name']}** · {v['kind']} · {SIGNATURE.get(v['signature'], v['signature'])}")
            for fact in v["visual_facts"]:
                st.write(f"- {fact}")
            diff = v["ocr_comparison"]
            if not diff["agree"]:
                st.warning(f"The text reading (OCR) and the vision model disagree on these values; check them in the "
                           f"picture. OCR only: {', '.join(diff['only_in_ocr']) or '-'} · vision only: "
                           f"{', '.join(diff['only_in_vision']) or '-'}")


def show_client_history(history: list[dict]) -> None:
    if not history:
        return
    with st.expander(f"Client history: {len(history)} earlier review(s) of this organisation"):
        for h in history:
            failed = ", ".join(f"{f['precheck_id']} ({f['final_verdict']})" for f in h["failed"]) or "nothing"
            st.write(f"**{h['reviewed_at'][:10]}** · {h['file_name']} · {h['status']} · did not pass: {failed}")


def confirm_doc_type(payload: dict) -> None:
    """The graph is paused in nodes.confirm_doc_type: the agent wasn't sure of the document type."""
    guess = payload["guess"]
    show_documents(payload.get("documents", []))
    st.warning(f"I'm not sure what kind of document this is (my guess: {guess['doc_type']}, "
               f"confidence {guess['confidence']:.0%}). Please choose:")
    # dict | dict merges two dicts: the catalog's types plus a "stop" option
    options = {o["id"]: o["name"] for o in payload["options"]} | {"unsupported": "None of these (stop here)"}
    choice = st.radio("Document type", list(options), format_func=options.get)
    if st.button("Continue", type="primary"):
        run(backend.resume, thread_id, choice)  # becomes interrupt()'s return value in the node


def review(payload: dict) -> None:
    """The graph is paused in nodes.assessor_review: one card per check, each with 👍/👎."""
    show_metadata(payload["classification"])
    show_documents(payload.get("documents", []))
    show_visual_findings(payload.get("visual_findings", []))
    show_client_history(payload.get("client_history", []))
    results = payload["results"]
    counts = {v: sum(r["verdict"] == v for r in results) for v in VERDICTS}
    st.write(" · ".join(f"{VERDICTS[v]}: **{n}**" for v, n in counts.items()))
    passages = {c["chunk_id"]: f"{c['chunk_id']} · {c['location']} · {c['text'][:80]}" for c in payload["chunks"]}

    # Collected while drawing the cards: the ratings to send, and 👎s that still lack a reason
    ratings, missing = [], []
    for r in results:
        pid = r["precheck_id"]
        with st.container(border=True):
            left, right = st.columns([4, 1])
            left.markdown(f"**{pid} · {r['title']}** — PCI DSS {r['requirement']}")
            right.markdown(f"### {VERDICTS[r['verdict']]}")
            st.write(r["reason"])
            if r.get("injection_suspected"):  # guardrails: a retrieved passage tries to instruct the reviewer
                st.warning("⚠ A passage used for this check looks like a prompt injection (text telling the "
                           "reviewer what to answer). Check the evidence yourself.")
            for h in r.get("history", []):
                st.caption(f"🕘 Previously '{h['final_verdict']}' in {h['file_name']} ({h['reviewed_at']}): {h['reason']}")
            if r["evidence_quote"]:
                st.markdown(f"> {r['evidence_quote']}\n\n— {r['location']}")
            elif r.get("evidence_by_table"):  # a "none of them" pass: code checked every row and flagged none
                st.markdown(f"> Evidence: code checked all {r['table_check']['rows_checked']} rows and flagged none."
                            f"\n\n— {r['location']}")
            if r.get("quote_repaired"):  # run_precheck asked once more because the first pass had no usable quote
                st.caption("ℹ The first answer had no usable quote; the agent was asked once more for the exact words.")
            if table := r.get("table_check"):  # the table rows checked by code (components/table_rules.py)
                st.caption(f"🧮 Code checked all {table['rows_checked']} table rows: {table['flagged_count']} flagged as "
                           f"{table['explain']}" + (" (blocks a pass)" if table["strict"] else ""))
                if table["flagged_count"]:
                    with st.expander("Flagged rows"):
                        for t in table["tables"]:
                            st.caption(f"{t['file_name']}, {t['location']} · columns used: "
                                       + ", ".join(f"{role} = {h}" for role, h in t["columns"].items()))
                            for row in t["flagged"]:
                                st.text(f"row {row['row_no']}: {row['text']}")
            with st.expander("Retrieved passages"):
                for c in r["retrieved"]:
                    flag = " · ⚠ flagged as possible prompt injection" if c.get("suspicious") else ""
                    # search_package_evidence: this file had none of the top 3, so its best passage was added
                    flag += " · added so every file in the package is seen" if c.get("added_for_file") else ""
                    st.caption(f"#{c.get('rank', '-')} · {c['chunk_id']} · {c['location']}{flag}")
                    st.text(c["text"])
            # key=...: every widget needs a unique key, since the same widgets repeat for each check.
            # index=None: nothing selected at first, so unrated checks stay unrated
            rating = st.radio("Is this answer correct?", ["👍", "👎"], key=f"rate_{pid}", horizontal=True, index=None)
            if rating == "👍":
                ratings.append({"precheck_id": pid, "rating": "up"})
            elif rating == "👎":  # a 👎 needs details: the right verdict, the cause and why
                a, b = st.columns(2)
                verdict = a.selectbox("Correct verdict", list(VERDICTS), key=f"verdict_{pid}", format_func=VERDICTS.get)
                cause = b.selectbox("Main cause", list(CAUSES), key=f"cause_{pid}", format_func=CAUSES.get)
                passage = st.selectbox("Passage that shows the right answer (optional)", [None, *passages],
                                       key=f"passage_{pid}", format_func=lambda k: "-" if k is None else passages[k])
                reason = st.text_area("Why", key=f"reason_{pid}", placeholder="e.g. the review date is in the revision table")
                if not reason.strip():
                    missing.append(pid)
                ratings.append({"precheck_id": pid, "rating": "down", "correct_verdict": verdict, "cause": cause,
                                "reason": reason.strip(),
                                "correct_passage": next((c for c in payload["chunks"] if c["chunk_id"] == passage), None)})

    st.caption(f"{len(ratings)} of {len(results)} rated. Unrated prechecks are not saved as feedback.")
    if st.button("Submit review", type="primary"):
        if missing:
            st.error(f"Please say why for: {', '.join(missing)}")
        else:
            # The graph continues (save_feedback -> summarize -> ...), unless an assessor turned a fail into a
            # pass: then the ratings wait for a lead assessor (agent/review_service.submit_review)
            run(backend.submit_review, thread_id, ratings)


def summary(values: dict) -> None:
    """Outcome table: the agent's verdict, the assessor's rating and the final verdict per check."""
    s = values["summary"]
    if s["status"] == "quarantined":  # card data found (components/guardrails.py): nothing was processed
        st.error(f"🛑 {s['message']}")
        for name, found in s.get("files", {}).items():
            st.caption(f"{name}: {', '.join(found)} (masked)")
        return
    if s["status"] in ("unsupported", "unreadable"):
        st.info(s["message"])
        return
    show_metadata(values["classification"])
    show_documents(values.get("documents", []))
    show_visual_findings(values.get("visual_findings", []))
    (st.success if s["status"] == "ready for assessor" else st.warning)(f"Status: **{s['status']}**")
    ratings = {r["precheck_id"]: r for r in values.get("review", [])}
    rows = []
    for r in values["checked_results"]:
        rating = ratings.get(r["precheck_id"], {})
        rows.append({
            "Precheck": f"{r['precheck_id']} · {r['title']}",
            "Agent": VERDICTS[r["verdict"]],
            "Assessor": {"up": "👍", "down": "👎"}.get(rating.get("rating"), "-"),
            "Final": VERDICTS[s["final_verdicts"][r["precheck_id"]]],
            "Note": rating.get("reason") or r["reason"],
        })
    st.dataframe(rows, use_container_width=True, hide_index=True)
    show_client_history(values.get("client_history", []))


def request_report() -> None:
    """The graph is paused in report.request_report: offer to write the client report."""
    st.subheader("Client report")
    st.caption("The agent writes a remediation report from the final verdicts, checks it "
               "(every open issue covered, your format followed, nothing invented) and revises it if needed.")
    instructions = st.text_input("How should it be written? (optional)",
                                 placeholder="e.g. as a table / short email to the client / bullet points")
    a, b = st.columns([1, 5])
    if a.button("Write client report", type="primary"):
        run(backend.resume, thread_id, {"instructions": instructions})
    if b.button("Skip"):
        run(backend.resume, thread_id, {"skip": True})


def show_report(report: dict) -> None:
    """The finished report, whether it passed the quality check, and every evaluation round."""
    st.subheader("Client report")
    if report["passed_quality_check"]:
        st.success(f"Passed the quality check after {report['revisions']} revision(s).")
    else:
        st.warning(f"Still has problems after {report['revisions']} revision(s): "
                   + " ".join(report["remaining_problems"]))
    with st.container(border=True):
        st.markdown(report["markdown"])
    name = values.get("file_name", "report")
    a, b = st.columns([1, 6])
    a.download_button("Download (.md)", report["markdown"], file_name=f"{name}_report.md")
    # A styled, self-contained HTML page (templates/client_report.html.j2) that can be emailed or printed
    b.download_button("Download (.html)", html_reports.client_report_html(values), file_name=f"{name}_report.html",
                      mime="text/html")
    with st.expander("Quality checks per round"):
        for r in report["rounds"]:
            st.write(f"**Round {r['round']}**: " + ("no problems" if not r["problems"] else ""))
            for p in r["problems"]:
                st.write(f"- {p}")


# ---------- Chat ----------

def show_chat() -> None:
    """Questions and follow-ups about this review, answered by the chat agent (agent/chat.py)."""
    st.caption("Ask about this review: what the documents say, why a check passed or failed, the client "
               "report, or what PCI DSS requires. Follow-up questions remember the conversation.")
    for m in backend.chat_history(thread_id):  # the saved conversation (it survives app restarts)
        with st.chat_message(m["role"]):
            st.markdown(m["content"])
    question = st.chat_input("e.g. Why did ISP-02 fail?")
    if question:
        with st.chat_message("user"):
            st.markdown(question)
        with st.chat_message("assistant"):
            with st.spinner("Looking it up ..."):
                reply = backend.chat_ask(thread_id, question)
            (st.warning if reply.get("refused") else st.markdown)(reply["answer"])
            if reply.get("redactions"):
                st.caption("🛡 Removed from this answer: " + "; ".join(reply["redactions"]))
            if reply["tools"]:  # what the agent looked up for this answer
                with st.expander("Looked up"):
                    for t in reply["tools"]:
                        st.caption(f"{t['name']}: " + ", ".join(f"{k} = {v}" for k, v in t["args"].items()))
    if backend.chat_history(thread_id) and st.button("Clear chat"):
        backend.chat_clear(thread_id)
        st.rerun()


# ---------- Router: which screen to draw ----------
# Decided only by where the graph is: paused at which interrupt ("type" set by each node's payload),
# or finished. Reopening a review from the sidebar therefore lands on exactly the right screen.
def held_for_lead(held: dict) -> None:
    """An assessor turned a fail into a pass: the ratings wait for a lead (role-aware approval)."""
    st.warning(f"⏸ Waiting for a lead assessor: {held['submitted_by']} turned a **fail** into a **pass** for "
               f"{', '.join(held['needs_lead'])}. A pass clears the finding for the client, so a second person decides.")
    by_id = {r["precheck_id"]: r for r in pending[0]["results"]} if pending else {}
    for r in held["ratings"]:
        if r["precheck_id"] in held["needs_lead"]:
            agent = by_id.get(r["precheck_id"], {})
            with st.container(border=True):
                st.markdown(f"**{r['precheck_id']}**: agent said **fail** ({agent.get('reason', '')})")
                st.markdown(f"{r['decided_by']} says **pass**: {r.get('reason') or '(no reason)'}")
                if agent.get("evidence_quote"):
                    st.markdown(f"> {agent['evidence_quote']}")
    if not user.is_lead:
        st.caption("You're signed in as an assessor: a lead assessor has to approve or reject this.")
        return
    a, b = st.columns(2)
    if a.button("Approve the override(s)", type="primary"):
        run(backend.decide_pending, thread_id, True)
    if b.button("Reject: keep the agent's fail"):
        run(backend.decide_pending, thread_id, False)


def show_review() -> None:
    if state.get("pending_review"):  # ratings held for a lead: nothing else to do until they decide
        held_for_lead(state["pending_review"])
    elif pending and pending[0]["type"] == "confirm_doc_type":
        confirm_doc_type(pending[0])
    elif pending and pending[0]["type"] == "report_request":
        summary(values)
        request_report()
    elif pending:  # the only other interrupt: the assessor review
        review(pending[0])
    elif "summary" in values:  # finished
        summary(values)
        if values.get("report"):
            show_report(values["report"])
    else:  # e.g. the database was reset, so the thread has no checkpoint
        st.info("No saved state for this review on this machine.")


TRAIL_ICON = {"request": "📨", "attempt": "⚙️", "llm_call": "🤖", "guardrail": "🛡️"}


def show_trail() -> None:
    """🧾 Trail (leads only): everything that happened to this review, for debugging. The data comes from
    agent/review_service.review_trail: requests, worker attempts, LLM calls with tokens, guardrail decisions,
    all tied together by their request id (components/request_context.py). Prompts and outputs are in Langfuse."""
    try:
        trail = backend.trail(thread_id)
    except Exception as exc:  # noqa: BLE001  (the trail is a debugging aid: never break the review screen)
        st.warning(f"Couldn't load the trail ({type(exc).__name__}: {exc})")
        return
    usage = trail["usage"]
    if usage:
        st.caption("Tokens used by this review (its chat included), per model. Cost only where the model has a "
                   "price in `llm_prices`; on a free tier it's what the review would cost on a paid one.")
        st.dataframe([{"Model": u["model"], "LLM calls": u["calls"], "Failed": u["failed_calls"],
                       "Input tokens": u["input_tokens"], "Output tokens": u["output_tokens"],
                       "Cost (USD)": u["cost_usd"] if u["cost_usd"] is not None else "—",
                       # effective price per million tokens (input and output together): see review_usage in init.sql
                       "$ / M tokens": u["usd_per_million"] if u.get("usd_per_million") is not None else "—"}
                      for u in usage],
                     use_container_width=True, hide_index=True)
    if trail.get("langfuse"):
        st.markdown(f"[Open the Langfuse session]({trail['langfuse']}) for the prompts and outputs of every call.")
    events = trail["events"]
    requests_seen = sorted({e["request_id"] for e in events if e.get("request_id")})
    show = st.selectbox("Request", ["All requests", *requests_seen]) if len(requests_seen) > 1 else "All requests"
    rows = []
    for e in events:
        if show != "All requests" and e.get("request_id") != show:
            continue
        what = e["what"]
        if what == "request":
            detail = (f"{e['kind']} by {e.get('user_name') or '-'} ({e.get('role') or '-'}) via {e['source']}"
                      f" · {e.get('http_status') or ''} {e.get('error') or ''} · {e.get('duration_ms') or '-'} ms")
        elif what == "attempt":
            detail = (f"{e['kind']} step, attempt {e.get('attempt') or 1} on {e.get('worker') or '-'} · {e['outcome']}"
                      f"{' · ' + e['error'] if e.get('error') else ''}")
        elif what == "llm_call":
            detail = (f"{e.get('node') or e.get('source') or '-'} · {e['model']} · {e['input_tokens']} → "
                      f"{e['output_tokens']} tokens · {e.get('latency_ms') or '-'} ms"
                      f"{' · ' + e['error'] if e.get('error') else ''}")
        else:
            detail = f"{e['kind']} · {e['action']}"
        rows.append({"Time": str(e["at"])[11:19], "": TRAIL_ICON[what], "What": what.replace("_", " "),
                     "Detail": detail, "Request": e.get("request_id") or "-"})
    st.dataframe(rows, use_container_width=True, hide_index=True)


# The chat needs the review's documents in the vector store and its results: available once the
# prechecks have run (from the assessor review onwards). Before that, only the review screen is shown.
# Leads also get the 🧾 Trail of the review, for debugging.
tabs = ["Review"] + (["💬 Chat"] if values.get("checked_results") else []) + (["🧾 Trail"] if user.is_lead else [])
if len(tabs) == 1:
    show_review()
else:
    drawn = dict(zip(tabs, st.tabs(tabs)))
    with drawn["Review"]:
        show_review()
    if "💬 Chat" in drawn:
        with drawn["💬 Chat"]:
            show_chat()
    if "🧾 Trail" in drawn:
        with drawn["🧾 Trail"]:
            show_trail()
