"""Streamlit review UI.

    .venv\\Scripts\\streamlit run app.py

Upload -> (confirm document type if the agent is unsure) -> results per precheck -> 👍/👎 -> summary
-> client report (written, checked and revised by the agent).
The graph state lives in Postgres per thread_id, so a review can be reopened from the Reviews list and
continued, even after Streamlit restarts. Every view is drawn from the review's saved state
(agent/review_service.review_state), read directly or through the review API (ui/backend.py).
Users sign in with a token; their role decides what they may approve (components/auth.py).

The app doesn't run reviews itself: each step (the start, and each answer to a pause) is put on a Redis
queue and run by a worker container (agent/review_jobs.py), so many users can start reviews without
slowing each other down. While a step is queued or running, the page shows its status and refreshes.
    docker compose up -d redis && docker compose --profile worker up -d     (or REVIEW_QUEUE=inline)

How Streamlit works: the WHOLE script runs again from top to bottom on every click. So the app keeps
no state of its own; it asks the graph "where is this review now?" (get_state) and draws the matching
screen. The only things remembered between reruns are st.session_state.thread_id (which review is open)
and new_review (the upload screen is open).

Layout of this file: setup and sign-in -> the Reviews page (list, upload, one review: view functions and
the router that picks which view to draw) -> navigation at the bottom. This file is the entry point:
st.navigation lists the pages (pages/*.py) only after sign-in, so none of them can be opened without it.
The look comes from .streamlit/config.toml, ui/theme.py and the helpers in ui/components.py.
"""

import os
from datetime import datetime, timezone
from functools import partial
from pathlib import Path

import pandas as pd
import streamlit as st

from components import html_reports
from components.auth import AuthError, User
from config import REVIEW_QUEUE
from ui import backend as ui_backend
from ui import components as ui
from ui.backend import Busy, Forbidden, parse_time
from ui.theme import inject_css

HERE = Path(__file__).resolve().parent  # absolute: deploy/hybrid/streamlit_app.py runs this file from elsewhere

st.set_page_config(page_title="PCI DSS Evidence Precheck", page_icon="🛡️", layout="wide")
inject_css()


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
    _, middle, _ = st.columns([1, 1.4, 1])
    with middle:
        st.space("large")
        ui.page_header("PCI DSS evidence precheck", "Sign in to review evidence submissions.")
        with st.form("sign_in", border=True):
            token = st.text_input("Access token", type="password",
                                  help="Issued by an administrator: scripts\\mcp_tokens.py issue <you> --for app --role assessor")
            if st.form_submit_button("Sign in", type="primary", width="stretch"):
                try:
                    st.session_state.user = ui_backend.sign_in(token)
                    st.session_state.token = token.strip()
                    st.rerun()
                except (AuthError, Exception) as exc:  # noqa: BLE001  (invalid token, or the API unreachable)
                    st.error(f"Couldn't sign in: {exc}")
        ui.footer()
    return None


user = signed_in_user()
if user is None:
    st.stop()
backend = ui_backend.get_backend(user, st.session_state.get("token", ""))

VERDICTS = {v: ui.verdict_name(v) for v in ui.VERDICT}  # pass -> "Pass"
CAUSES = ui.CAUSES

# The open review, set by review_page() on each run and read by the view functions below
thread_id: str | None = None
state: dict = {}
values: dict = {}
pending: list = []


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


def open_review(tid: str) -> None:
    st.session_state.thread_id = tid
    st.session_state.pop("new_review", None)


def close_review() -> None:
    st.session_state.pop("thread_id", None)
    st.session_state.pop("new_review", None)


# ---------- Reviews list ----------

def show_queue() -> None:
    """The landing page: counts by status, and every review in a table; selecting a row opens it."""
    head, action = st.columns([4, 1], vertical_alignment="bottom")
    with head:
        ui.page_header("Reviews", "Evidence submissions checked against PCI DSS v4.0.1 before an assessor reviews them.")
    if action.button("New review", type="primary", icon=":material/add:", width="stretch"):
        st.session_state.new_review = True
        st.rerun()

    reviews = backend.list_reviews(50)  # from the Postgres `runs` table, newest first
    by_status = {s: sum(r["status"] == s for r in reviews) for s in ui.STATUS}
    a, b, c, d = st.columns(4)
    with a:
        ui.kpi("Awaiting review", by_status["awaiting review"] + by_status["awaiting lead approval"], "awaiting")
    with b:
        ui.kpi("Needs rework", by_status["needs rework"], "insufficient")
    with c:
        ui.kpi("Ready for assessor", by_status["ready for assessor"], "pass")
    with d:
        ui.kpi("Reviews", len(reviews), "total", help="The latest 50 reviews started in the app")

    if not reviews:
        st.info("No reviews yet. Start one with **New review**.", icon=":material/inbox:")
        ui.footer()
        return
    present = [s for s in ui.STATUS if by_status[s]] + sorted({r["status"] for r in reviews} - set(ui.STATUS))
    chosen = st.pills("Status", present, selection_mode="multi", format_func=str.capitalize,
                      label_visibility="collapsed", key="queue_filter")
    shown = [r for r in reviews if not chosen or r["status"] in chosen]
    table = pd.DataFrame([{
        "File": r["file_name"] or "(unnamed upload)",
        "Document type": ui.humanize(r.get("doc_type")),
        "Status": (r["status"] or "-").capitalize(),
        "Started": parse_time(r["created_at"]),
        "Last change": parse_time(r.get("updated_at") or r["created_at"]),
    } for r in shown])
    colours = {s.capitalize(): {"red": "#C62828", "orange": "#B26A00", "green": "#2E7D32", "blue": "#1F4E79",
                                "violet": "#6D28D9"}.get(c, "#64748B") for s, (c, _) in ui.STATUS.items()}
    styled = table.style.map(lambda s: f"color: {colours.get(s, '#64748B')}; font-weight: 600", subset=["Status"])
    # Selecting a row opens the review in the selection callback, which runs before the next script run:
    # one run draws the review, instead of the list being drawn once more and then replaced
    st.dataframe(
        styled, hide_index=True, width="stretch", selection_mode="single-row", key="queue",
        on_select=partial(open_selected, [r["thread_id"] for r in shown]),  # st.dataframe has no args=
        column_config={"Started": st.column_config.DatetimeColumn(format="D MMM YYYY, HH:mm"),
                       "Last change": st.column_config.DatetimeColumn(format="D MMM YYYY, HH:mm")})
    st.caption("Select a row to open the review.")
    ui.footer()


def open_selected(thread_ids: list[str]) -> None:
    """on_select of the Reviews table. The table isn't drawn while a review is open, so Streamlit drops its
    selection and the list comes back unselected."""
    rows = st.session_state["queue"].selection.rows
    if rows:
        open_review(thread_ids[rows[0]])


# ---------- New review ----------

def show_upload() -> None:
    if st.button("All reviews", icon=":material/arrow_back:", type="tertiary"):
        close_review()
        st.rerun()
    ui.page_header("New review", "Upload the files of one evidence submission. Each precheck searches all of them.")
    with st.container(border=True):
        # Whose evidence it is: one of the signed-in user's clients (the token's clients claim; all for a lead).
        # Analytics shows the review only to users assigned to that client (row-level security, docker/analytics.sql)
        clients = backend.clients()
        if not clients:
            st.warning("Your sign-in has no clients assigned, so you can't start a review. Ask a lead for a token "
                       "with your clients (scripts/mcp_tokens.py issue ... --client ID).")
            return
        names = {c["client_id"]: c["name"] for c in clients}
        client_id = st.selectbox("Client", list(names), format_func=names.get,
                                 index=0 if len(names) == 1 else None, placeholder="Choose the client")
        # accept_multiple_files: one review can cover an evidence package (e.g. a policy + its signed approval page)
        # Images (screenshots of firewall rules, photos of a signed page) are read with OCR, like a scanned PDF;
        # spreadsheets (an Excel register, a CSV export) are read cell by cell and their rows checked by code
        uploads = st.file_uploader("Evidence documents (PDF, DOCX, PNG/JPG screenshots and photos, or XLSX/CSV exports). Add every file "
                                   "that belongs to this submission; each precheck searches all of them.",
                                   type=["pdf", "docx", "png", "jpg", "jpeg", "xlsx", "csv"], accept_multiple_files=True)
        images = [u for u in uploads or [] if u.name.lower().endswith((".png", ".jpg", ".jpeg"))]
        if images:  # a quick look at the pictures, so the uploader can see they're the right ones
            st.image([u.getvalue() for u in images], caption=[u.name for u in images], width=180)
        st.caption("What happens next: the agent reads the files, works out the document type (it asks you if "
                   "unsure), runs every precheck for that type, and then waits for your review. It takes a few "
                   "minutes; you can leave this page and come back.")
        if st.button("Run prechecks", type="primary", icon=":material/play_arrow:", disabled=not uploads or not client_id):
            # agent/review_service.start_review saves the files, records the run and queues the first step
            # (a worker runs the graph until the first pause, or the end)
            try:
                open_review(backend.start_review([(u.name, u.getvalue()) for u in uploads], client_id))
                st.rerun()
            except Forbidden as e:
                st.error(str(e))
            except Exception as e:  # noqa: BLE001  (Redis or the API down)
                st.error(f"Couldn't start the review ({type(e).__name__}: {e}). Is Redis running, and a worker?")


# ---------- One review: where it is ----------

def review_status() -> str:
    """The status shown next to the file name, from the same facts the router uses."""
    if state["job"] is not None:
        return "running"
    if state.get("pending_review"):
        return "awaiting lead approval"
    if pending:
        kind = pending[0]["type"]
        if kind == "confirm_doc_type":
            return "needs document type"
        if kind == "report_request":
            return values["summary"]["status"]
        return "awaiting review"
    return values.get("summary", {}).get("status", "")


def show_progress() -> None:
    """The stepper: Upload -> Document type -> Prechecks -> Assessor review -> Client report."""
    summary_status = values.get("summary", {}).get("status")
    if summary_status in ("quarantined", "unsupported", "unreadable"):
        return  # stopped before the prechecks: the message says why
    if state["job"] is not None:
        current = 4 if "summary" in values else 3 if values.get("checked_results") else 2
    elif state.get("pending_review"):
        current = 3
    elif pending:
        current = {"confirm_doc_type": 1, "report_request": 4}.get(pending[0]["type"], 3)
    elif "summary" in values:
        current = len(ui.STEPS)
    else:
        return
    # finished without a client report (skipped, or not needed)
    skipped = (4,) if current == len(ui.STEPS) and not values.get("report") else ()
    ui.stepper(current, skipped)


def show_top_bar() -> None:
    if st.button("All reviews", icon=":material/arrow_back:", type="tertiary"):
        close_review()
        st.rerun()
    name, badge = st.columns([5, 1], vertical_alignment="center")
    with name:
        ui.page_header(state["file_name"])
    if status := review_status():  # none when the review has no saved state on this machine
        with badge, st.container(horizontal_alignment="right"):
            ui.status_badge(status)
    show_progress()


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
        st.info(f"Queued: number {place} in line, waiting for a free worker. This page updates by itself; "
                "you can close it and come back.", icon=":material/schedule:")
    elif job["status"] == "started":
        since = parse_time(job["started_at"])
        minutes = int((datetime.now(timezone.utc) - since.replace(tzinfo=since.tzinfo or timezone.utc))
                      .total_seconds() // 60) if since else 0
        attempt = f" (attempt {job['attempt']} of {job['max_attempts']})" if job["attempt"] > 1 else ""
        st.info(f"Running{attempt}: started {minutes} min ago. Reading the documents and running the checks "
                "takes a few minutes; this page updates by itself.", icon=":material/progress_activity:")
    elif job["status"] == "retrying":  # an attempt failed; the next one comes by itself
        wait = f"next try in {job['next_try_in']} s" if job["next_try_in"] else "trying again now"
        st.warning(f"Retrying automatically (attempt {job['attempt']} of {job['max_attempts']}, {wait}) "
                   f"after an error: {job['error']}. It continues from the last saved step; nothing to do.",
                   icon=":material/autorenew:")
    else:  # failed: retries used up, or an error that won't fix itself
        st.error(f"This review step failed: {job['error']}", icon=":material/error:")
        if job["permanent"]:
            st.caption("This kind of error won't fix itself (e.g. a missing or unreadable file), so it wasn't "
                       "retried automatically.")
        else:
            st.caption(f"Tried {job['attempts']} time(s) automatically.")
        if st.button("Retry", type="primary", icon=":material/replay:"):
            backend.retry(thread_id)  # continues from the last saved step, with the automatic retries again
            st.rerun()


# ---------- Views ----------
# Each function draws one screen. Buttons queue the answer with run(backend.resume, thread_id, answer).

def show_metadata(classification: dict) -> None:
    ui.kv_grid([("Document type", ui.humanize(classification.get("doc_type"))),
                ("Organisation", classification.get("organisation")),
                ("Document date", classification.get("document_date")),
                ("Version", classification.get("version")),
                ("Approver", classification.get("approver"))])


def show_documents(documents: list[dict]) -> None:
    """The files of the package, each with the type the agent detected for it."""
    if len(documents) < 2:
        return
    st.caption("Evidence package. The package type comes from the main file; the others are supporting evidence.")
    st.dataframe([{
        "File": d["file_name"],
        "Detected type": ui.humanize(d.get("classification", {}).get("doc_type", "no text")),
        "Confidence": f"{d['classification']['confidence']:.0%}" if d.get("classification") else "-",
        "Chunks": d["n_chunks"],
    } for d in documents], width="stretch", hide_index=True)


SIGNATURE = {"handwritten": "handwritten signature seen", "typed_only": "name typed, no handwritten signature",
             "none": "signature line empty", "not_applicable": "not a signed document"}


def show_visual_findings(findings: list[dict]) -> None:
    """The vision step (components/vision.py): what a vision model saw in each picture after OCR.
    Context for the assessor, not evidence: the verdicts' quotes come from the OCR text."""
    if not findings:
        return
    seen = [v for v in findings if v.get("sent")]
    with st.expander(f"Vision check · {len(findings)} picture(s) · context only, not evidence",
                     icon=":material/image_search:"):
        for v in seen:
            st.markdown(f"**{v['file_name']}** · {v['kind']} · {SIGNATURE.get(v['signature'], v['signature'])}")
            for fact in v["visual_facts"]:
                st.markdown(f"- {fact}")
            diff = v["ocr_comparison"]
            if not diff["agree"]:
                st.warning(f"The text reading (OCR) and the vision model disagree on these values; check them in the "
                           f"picture. OCR only: {', '.join(diff['only_in_ocr']) or '-'} · vision only: "
                           f"{', '.join(diff['only_in_vision']) or '-'}")
        for v in findings:
            if not v.get("sent"):
                st.caption(f"{v['file_name']}: not sent to the vision model ({v['skipped']}). "
                           "Judged on its OCR text only.")


def show_client_history(history: list[dict]) -> None:
    if not history:
        return
    with st.expander(f"Client history · {len(history)} earlier review(s) of this client",
                     icon=":material/history:"):
        for h in history:
            failed = ", ".join(f"{f['precheck_id']} ({f['final_verdict']})" for f in h["failed"]) or "nothing"
            st.markdown(f"**{h['reviewed_at'][:10]}** · {h['file_name']} · {h['status']} · did not pass: {failed}")


def confirm_doc_type(payload: dict) -> None:
    """The graph is paused in nodes.confirm_doc_type: the agent wasn't sure of the document type."""
    guess = payload["guess"]
    show_documents(payload.get("documents", []))
    with st.container(border=True):
        st.markdown("#### Confirm the document type")
        st.caption(f"The agent isn't sure what kind of document this is (its guess: "
                   f"{ui.humanize(guess['doc_type'])}, confidence {guess['confidence']:.0%}). The prechecks depend "
                   "on the type, so please choose.")
        # dict | dict merges two dicts: the catalog's types plus a "stop" option
        options = {o["id"]: o["name"] for o in payload["options"]} | {"unsupported": "None of these (stop here)"}
        choice = st.radio("Document type", list(options), format_func=options.get)
        if st.button("Continue", type="primary", icon=":material/arrow_forward:"):
            run(backend.resume, thread_id, choice)  # becomes interrupt()'s return value in the node


def verdict_counts(verdicts: list[str]) -> None:
    cols = st.columns(len(ui.VERDICT_ORDER))
    for col, v in zip(cols, ui.VERDICT_ORDER):
        with col:
            ui.kpi(VERDICTS[v], sum(x == v for x in verdicts), v)


def check_groups(results: list[dict], doc_type: str | None) -> list[tuple[str, list[dict]]]:
    """The checks under their headings (each result's `group`, set by nodes.load_prechecks): the common
    document-control checks first, then the document type's own. Problems first inside a group."""
    order = {v: i for i, v in enumerate(ui.VERDICT_ORDER)}
    groups: dict[str, list[dict]] = {}
    for r in results:  # results come in catalog order; a review from before groups existed gets one by requirement
        name = r.get("group") or (ui.GENERAL_GROUP if r.get("requirement") == "General" else ui.humanize(doc_type))
        groups.setdefault(name, []).append(r)
    ordered = sorted(groups.items(), key=lambda g: g[0] != ui.GENERAL_GROUP)
    return [(name, sorted(rs, key=lambda r: order.get(r["verdict"], 9))) for name, rs in ordered]


def check_details(r: dict) -> None:
    """Everything behind one check's row: the agent's reason, the quote, the table check, the passages."""
    st.markdown(f"**{r['precheck_id']} · {r['title']}** · {r.get('question', '')}")
    st.markdown(f"**Agent's reason:** {r['reason']}")
    if r.get("injection_suspected"):  # guardrails: a retrieved passage tries to instruct the reviewer
        st.warning("A passage used for this check looks like a prompt injection (text telling the "
                   "reviewer what to answer). Check the evidence yourself.", icon=":material/gpp_maybe:")
    for h in r.get("history", []):
        st.caption(f":material/history: Previously '{h['final_verdict']}' in {h['file_name']} "
                   f"({h['reviewed_at']}): {h['reason']}")
    if r["evidence_quote"]:
        st.markdown(f"> {r['evidence_quote']}\n\n:gray[— {r['location']}]")
    elif r.get("evidence_by_table"):  # a "none of them" pass: code checked every row and flagged none
        st.markdown(f"> Evidence: code checked all {r['table_check']['rows_checked']} rows and flagged none."
                    f"\n\n:gray[— {r['location']}]")
    elif r.get("unverified_quote"):
        st.caption(f":material/warning: The agent's quote wasn't found in the document: \"{r['unverified_quote']}\"")
    if r.get("quote_repaired"):  # run_precheck asked once more because the first pass had no usable quote
        st.caption(":material/info: The first answer had no usable quote; the agent was asked once more "
                   "for the exact words.")
    if table := r.get("table_check"):  # the table rows checked by code (components/table_rules.py)
        st.caption(f":material/table_rows: Code checked all {table['rows_checked']} table rows: "
                   f"{table['flagged_count']} flagged as {table['explain']}"
                   + (" (blocks a pass)" if table["strict"] else "") + ". The rows are in *Tables in the package*.")
    st.caption("Retrieved passages")
    for c in r["retrieved"]:
        flag = " · ⚠ flagged as possible prompt injection" if c.get("suspicious") else ""
        # search_package_evidence: this file had none of the top 3, so its best passage was added
        flag += " · added so every file in the package is seen" if c.get("added_for_file") else ""
        # nodes._front_chunks: the file's title block, where an export's date sits (GEN-DATE)
        flag += " · the file's title block, added for the date" if c.get("added_as_front") else ""
        st.caption(f"#{c.get('rank', '-')} · {c['chunk_id']} · {c['location']}{flag}")
        st.text(c["text"])


def rating_strip(group: list[dict]) -> dict[str, str | None]:
    """One 👍/👎 per check of a group, side by side under its table. key=rate_<id>: unchanged from the card
    layout, so a half-rated review keeps its ratings. No default: unrated checks stay unrated."""
    picked = {}
    with st.container(horizontal=True, gap="medium"):
        for r in group:
            picked[r["precheck_id"]] = st.segmented_control(
                r["precheck_id"], ["👍", "👎"], key=f"rate_{r['precheck_id']}",
                format_func=lambda v: ":material/thumb_up:" if v == "👍" else ":material/thumb_down:",
                help=f"{r['title']}: is the agent's answer correct?")
    return picked


def wrong_form(r: dict, passages: dict, chunks: list[dict], ratings: list, missing: list) -> None:
    """A 👎 needs details: the right verdict, the cause and why (saved as feedback; stage 2 learns from it)."""
    pid = r["precheck_id"]
    with st.container(border=True, key=f"card_{r['verdict']}_{pid}"):
        st.markdown(f"**{pid} · {r['title']}**: the agent said **{VERDICTS[r['verdict']]}**. What's right?")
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
                    "correct_passage": next((c for c in chunks if c["chunk_id"] == passage), None)})


def show_registers(values: dict) -> None:
    """The package's tables one row per item (an asset register, a training log, a rule export), with the columns
    the agent matched titled by what they hold, and the checks that flagged each row. Every row, however many:
    st.dataframe scrolls, sorts and searches."""
    maps, findings = values.get("table_maps") or {}, values.get("table_findings") or {}
    mapped = [t for t in values.get("tables") or [] if any(i is not None for i in
                                                            (maps.get(t["table_id"]) or {}).get("columns", {}).values())]
    if not mapped:
        return
    built = []
    for t in mapped:
        flags = ui.register_flags(t["table_id"], findings)
        built.append((t, flags, ui.register_rows(t, maps[t["table_id"]], list(maps[t["table_id"]]["columns"]), flags)))
    n_rows, n_flagged = sum(len(rows) for *_, rows in built), sum(len(f) for _, f, _ in built)
    title = f"Tables in the package · {n_rows} rows" + (f" · {n_flagged} flagged" if n_flagged else "")
    with st.expander(title, icon=":material/table_view:", expanded=bool(n_flagged)):
        for t, flags, rows in built:
            tid = t["table_id"]
            used = ", ".join(f"{ui.role_label(role)} = \"{head}\""
                             for role, head in _client_headers(t, maps[tid]).items())
            st.markdown(f"**{t['file_name']}** · {t['location']} · {len(rows)} rows"
                        + (f" · :red[{len(flags)} flagged]" if flags else ""))
            st.caption(f"Columns the agent matched (their names in the file): {used}")
            with st.container(horizontal=True):
                only = st.toggle("Only flagged rows", key=f"reg_flagged_{tid}", disabled=not flags)
                every = st.toggle("All columns", key=f"reg_all_{tid}")
            if every:
                rows = ui.register_rows(t, maps[tid], list(maps[tid]["columns"]), flags, all_columns=True)
            if only:
                rows = [r for r in rows if r["Flagged by"]]
            frame = pd.DataFrame(rows)
            # "Flagged by" right after the row number: with many columns it would sit past the scroll edge
            st.dataframe(frame.style.apply(lambda row: ["background-color: #FDECEA" if row["Flagged by"] else ""]
                                           * len(row), axis=1),
                         width="stretch", hide_index=True,
                         column_order=["Row", "Flagged by", *(c for c in frame.columns if c not in ("Row", "Flagged by"))],
                         column_config={"Row": st.column_config.NumberColumn(width="small"),
                                        "Flagged by": st.column_config.TextColumn(width="medium")})


def _client_headers(table: dict, tmap: dict) -> dict[str, str]:
    """Role -> the client's own header of that column."""
    head = table["rows"][tmap["header_row"]] if table.get("rows") else []
    return {role: head[i] for role, i in tmap["columns"].items() if i is not None and i < len(head)}


def show_secrets_masked(secrets: dict | None) -> None:
    """Files in which passwords, keys or tokens were masked before any LLM saw them (components/guardrails.py).
    The setting's name is kept, so the checks still work; the assessor should ask the client for a clean copy."""
    if not secrets:
        return
    names = "; ".join(f"{name}: {', '.join(k.replace('_', ' ').lower() for k in kinds)}" for name, kinds in secrets.items())
    st.warning(f"Secrets were found and masked before the review ({names}). Evidence shouldn't carry live "
               "credentials: ask the client for a copy with them removed, and to change them.", icon=":material/key_off:")


def review(payload: dict) -> None:
    """The graph is paused in nodes.assessor_review. Each group of checks is one table (what each check asks, the
    value found, where, the verdict); a 👍/👎 per check under it; a 👎 opens its form. The reasons, quotes and
    passages are one click away, in the group's Details."""
    show_metadata(payload["classification"])
    show_documents(payload.get("documents", []))
    show_secrets_masked(values.get("secrets_masked"))
    show_visual_findings(payload.get("visual_findings", []))
    show_client_history(payload.get("client_history", []))
    results = payload["results"]
    verdict_counts([r["verdict"] for r in results])
    show_registers(values)
    passages = {c["chunk_id"]: f"{c['chunk_id']} · {c['location']} · {c['text'][:80]}" for c in payload["chunks"]}

    # Collected while drawing: the ratings to send, and 👎s that still lack a reason
    ratings, missing = [], []
    for name, group in check_groups(results, payload.get("doc_type")):
        st.markdown(f"##### {name}")
        st.html(ui.findings_table(group))
        picked = rating_strip(group)
        for r in group:
            if picked[r["precheck_id"]] == "👍":
                ratings.append({"precheck_id": r["precheck_id"], "rating": "up"})
            elif picked[r["precheck_id"]] == "👎":
                wrong_form(r, passages, payload["chunks"], ratings, missing)
        with st.expander("Details: the agent's reasons, quotes and passages", icon=":material/notes:"):
            for tab, r in zip(st.tabs([r["precheck_id"] for r in group]), group):
                with tab:
                    check_details(r)

    with st.container(border=True):
        bar, button = st.columns([4, 1], vertical_alignment="center")
        bar.progress(len(ratings) / len(results) if results else 0.0,
                     text=f"{len(ratings)} of {len(results)} rated. Unrated prechecks are not saved as feedback.")
        if button.button("Submit review", type="primary", icon=":material/send:", width="stretch"):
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
        st.error(s["message"], icon=":material/gpp_bad:")
        for name, found in s.get("files", {}).items():
            st.caption(f"{name}: {', '.join(found)} (masked)")
        return
    if s["status"] in ("unsupported", "unreadable"):
        st.info(s["message"], icon=":material/info:")
        return
    show_metadata(values["classification"])
    show_documents(values.get("documents", []))
    show_secrets_masked(values.get("secrets_masked"))
    show_visual_findings(values.get("visual_findings", []))
    final = s["final_verdicts"]
    verdict_counts(list(final.values()))
    show_registers(values)
    ratings = {r["precheck_id"]: r for r in values.get("review", [])}
    rows = []
    for r in values["checked_results"]:
        rating = ratings.get(r["precheck_id"], {})
        rows.append({
            "Precheck": f"{r['precheck_id']} · {r['title']}",
            "Found": ui.found_summary(r),
            "Agent": VERDICTS[r["verdict"]],
            "Assessor": {"up": "👍", "down": "👎"}.get(rating.get("rating"), "-"),
            "Final": VERDICTS[final[r["precheck_id"]]],
            "Assessor's note": rating.get("reason") or "",
        })
    colour = {"Fail": "#C62828", "Insufficient": "#B26A00", "Pass": "#2E7D32"}
    st.dataframe(pd.DataFrame(rows).style.map(lambda v: f"color: {colour.get(v, 'inherit')}; font-weight: 600",
                                              subset=["Agent", "Final"]),
                 width="stretch", hide_index=True,
                 column_config={"Found": st.column_config.TextColumn(width="large")})
    show_client_history(values.get("client_history", []))


def request_report() -> None:
    """The graph is paused in report.request_report: offer to write the client report."""
    with st.container(border=True):
        st.markdown("#### Client report")
        st.caption("The agent writes a remediation report from the final verdicts, checks it "
                   "(every open issue covered, your format followed, nothing invented) and revises it if needed.")
        instructions = st.text_input("How should it be written? (optional)",
                                     placeholder="e.g. as a table / short email to the client / bullet points")
        with st.container(horizontal=True):
            if st.button("Write client report", type="primary", icon=":material/edit_document:"):
                run(backend.resume, thread_id, {"instructions": instructions})
            if st.button("Skip"):
                run(backend.resume, thread_id, {"skip": True})


def show_report(report: dict) -> None:
    """The finished report, whether it passed the quality check, and every evaluation round."""
    st.markdown("#### Client report")
    if report["passed_quality_check"]:
        st.success(f"Passed the quality check after {report['revisions']} revision(s).", icon=":material/verified:")
    else:
        st.warning(f"Still has problems after {report['revisions']} revision(s): "
                   + " ".join(report["remaining_problems"]))
    with st.container(border=True):
        st.markdown(report["markdown"])
    name = values.get("file_name", "report")
    with st.container(horizontal=True):
        st.download_button("Download (.md)", report["markdown"], file_name=f"{name}_report.md",
                           icon=":material/download:")
        # A styled, self-contained HTML page (templates/client_report.html.j2) that can be emailed or printed
        st.download_button("Download (.html)", html_reports.client_report_html(values),
                           file_name=f"{name}_report.html", mime="text/html", icon=":material/download:")
    with st.expander("Quality checks per round"):
        for r in report["rounds"]:
            st.markdown(f"**Round {r['round']}**: " + ("no problems" if not r["problems"] else ""))
            for p in r["problems"]:
                st.markdown(f"- {p}")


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
    if backend.chat_history(thread_id) and st.button("Clear chat", icon=":material/delete_sweep:"):
        backend.chat_clear(thread_id)
        st.rerun()


# ---------- Router: which screen to draw ----------
# Decided only by where the graph is: paused at which interrupt ("type" set by each node's payload),
# or finished. Reopening a review from the list therefore lands on exactly the right screen.
def held_for_lead(held: dict) -> None:
    """An assessor turned a fail into a pass: the ratings wait for a lead (role-aware approval)."""
    st.warning(f"Waiting for a lead assessor: {held['submitted_by']} turned a **fail** into a **pass** for "
               f"{', '.join(held['needs_lead'])}. A pass clears the finding for the client, so a second person decides.",
               icon=":material/pause_circle:")
    by_id = {r["precheck_id"]: r for r in pending[0]["results"]} if pending else {}
    for r in held["ratings"]:
        if r["precheck_id"] in held["needs_lead"]:
            agent = by_id.get(r["precheck_id"], {})
            with st.container(border=True, key=f"card_fail_{r['precheck_id']}"):
                st.markdown(f"**{r['precheck_id']}**: agent said **fail** ({agent.get('reason', '')})")
                st.markdown(f"{r['decided_by']} says **pass**: {r.get('reason') or '(no reason)'}")
                if agent.get("evidence_quote"):
                    st.markdown(f"> {agent['evidence_quote']}")
    if not user.is_lead:
        st.caption("You're signed in as an assessor: a lead assessor has to approve or reject this.")
        return
    with st.container(horizontal=True):
        if st.button("Approve the override(s)", type="primary", icon=":material/check:"):
            run(backend.decide_pending, thread_id, True)
        if st.button("Reject: keep the agent's fail", icon=":material/close:"):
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
    """Trail (leads only): everything that happened to this review, for debugging. The data comes from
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
                     width="stretch", hide_index=True)
    if trail.get("langfuse"):
        st.markdown(f"[Open the Langfuse session]({trail['langfuse']}) for the prompts and outputs of every call.")
    events = trail["events"]
    if not events:
        st.info("Nothing recorded for this review yet. Requests, worker attempts, LLM calls and guardrail "
                "decisions appear here as they happen (reviews started before the trail existed have none).",
                icon=":material/receipt_long:")
        return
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
    st.dataframe(rows, width="stretch", hide_index=True)


# ---------- The Reviews page ----------

def review_page() -> None:
    """No review open: the list (or the upload screen). A review open: its screen, drawn from its saved state."""
    global thread_id, state, values, pending
    thread_id = st.session_state.get("thread_id")
    if not thread_id:
        if st.session_state.get("new_review"):
            show_upload()
        else:
            show_queue()
        return

    # Where is this review? (agent/review_service.review_state, directly or through the API)
    #   values  = the saved state (chunks, results, summary, report, ...)
    #   pending = the payloads of any interrupt the graph is waiting at (empty if it's running or finished)
    #   job     = its queued or running step, if any
    state = backend.state(thread_id)
    values, pending = state["values"], state["pending"]
    show_top_bar()
    if state["job"] is not None:
        show_job_status(thread_id)
        return
    if "flash" in st.session_state:
        st.info(st.session_state.pop("flash"))

    # The chat needs the review's documents in the vector store and its results: available once the
    # prechecks have run (from the assessor review onwards). Before that, only the review screen is shown.
    # Leads also get the Trail of the review, for debugging.
    tabs = ([":material/fact_check: Review"]
            + ([":material/chat: Chat"] if values.get("checked_results") else [])
            + ([":material/receipt_long: Trail"] if user.is_lead else []))
    if len(tabs) == 1:
        show_review()
        return
    drawn = dict(zip(tabs, st.tabs(tabs)))
    for label, draw in ((":material/fact_check: Review", show_review), (":material/chat: Chat", show_chat),
                        (":material/receipt_long: Trail", show_trail)):
        if label in drawn:
            with drawn[label]:
                draw()


# ---------- Navigation ----------
# Pages that read the database directly (local_only in ui/session.py) are listed only where the app runs
# next to the agent, not where it talks to it through the API. The UI container (Dockerfile.app) doesn't
# copy pages/, so a page is listed only if its file is there.

reviews = st.Page(review_page, title="Reviews", icon=":material/fact_check:", default=True)
nav = {"Reviews": [reviews]}
if (HERE / "pages" / "assistant.py").is_file():
    nav["Reviews"].append(st.Page(HERE / "pages" / "assistant.py", title="Assistant", icon=":material/assistant:",
                                  url_path="assistant"))
if not ui_backend.api_url():
    nav["Insights"] = [
        st.Page(HERE / "pages" / "analytics.py", title="Analytics", icon=":material/monitoring:", url_path="analytics"),
        st.Page(HERE / "pages" / "thumbs_down_analysis.py", title="Feedback analysis", icon=":material/thumb_down:",
                url_path="feedback"),
    ]
page = st.navigation(nav)

with st.sidebar:
    if st.button("New review", type="primary", icon=":material/add:", width="stretch", key="sidebar_new"):
        st.session_state.pop("thread_id", None)
        st.session_state.new_review = True
        st.switch_page(reviews)
    st.divider()
    st.caption(f":material/account_circle: **{user.name}** · {user.role.replace('_', ' ')}"
               + (" · via the API" if ui_backend.api_url() else ""))
    if st.button("Sign out", icon=":material/logout:", type="tertiary"):
        for key in ("user", "token", "thread_id", "new_review"):
            st.session_state.pop(key, None)
        st.rerun()

page.run()
