"""Runs, assessor feedback and corrections in Postgres (tables in docker/init.sql).

runs         one row per review run: file, document type, results, assessor review, summary, client report
feedback     one row per rated precheck (👍 and 👎), with the retrieved chunks and the cause of a 👎.
             Stage 2 reads it for training pairs and hard negatives (feedback_rows).
corrections  👎 rows only, by precheck_id. Recent ones are added to that precheck's prompt.

Nested data (results, retrieved chunks, ...) is stored as JSONB.

Plain SQL with psycopg (no ORM). Values are always passed as parameters (%s placeholders), never
pasted into the SQL text, so a quote in a file name can't break or inject into a query.
Every row is linked to a review by thread_id: the same id as the LangGraph checkpoint thread.
"""

import json
import re
from datetime import datetime, timezone
from functools import lru_cache, partial
from pathlib import Path

from psycopg.types.json import Jsonb

from config import CORRECTIONS_POOL, EMBED_BACKEND
from storage.postgres_store import get_pool

# The columns update_run may set (protects against typos and against writing to a column that
# doesn't exist), and the columns that hold nested data (stored as JSONB)
RUN_COLUMNS = {"file_name", "source", "status", "doc_type", "classification", "results", "review", "summary", "report",
               "pending_review", "client_id"}
JSON_COLUMNS = {"classification", "results", "review", "summary", "report", "retrieved", "correct_passage",
                "pending_review"}
_dumps = partial(json.dumps, default=str, ensure_ascii=False)  # dates inside nested data become text


def _value(column: str, value):
    """Python value -> what psycopg should send: dicts/lists for JSONB columns are wrapped in Jsonb()."""
    return Jsonb(value, dumps=_dumps) if column in JSON_COLUMNS and value is not None else value


@lru_cache(maxsize=1)  # runs once per process: the first query creates any missing tables
def _ensure_tables() -> None:
    # Same SQL Docker runs on first start; repeated here so an existing database gets new tables too
    sql = (Path(__file__).resolve().parents[1] / "docker" / "init.sql").read_text(encoding="utf-8")
    with get_pool().connection() as conn:
        for statement in sql.split(";"):  # one statement per execute (the pool's connections use prepare)
            if re.sub(r"--[^\n]*", "", statement).strip():  # skip pieces that are only comments
                conn.execute(statement)


def _execute(sql: str, params=None, many: bool = False) -> list[dict]:
    """Runs one SQL statement and returns its rows as dicts (empty list for INSERT/UPDATE).
    many=True runs it once per item of params (used to insert many rows)."""
    _ensure_tables()
    # Borrow a connection from the pool; `with` gives it back automatically, even after an error
    with get_pool().connection() as conn:
        cur = conn.cursor()
        if many:
            cur.executemany(sql, params)
            return []
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []  # cur.description is None when no rows come back


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------- runs ----------

def start_run(thread_id: str, file_name: str, source: str = "app", client_id: str | None = None) -> None:
    """A new row when a review starts. source: "app", "run_samples" or "test" (the sidebar shows only app runs).
    client_id: whose evidence it is (the clients table); analytics shows the row only to users assigned to it.

    ON CONFLICT ... DO UPDATE = an "upsert": insert, or update the row if this thread_id already exists."""
    _execute(
        """INSERT INTO runs (thread_id, file_name, source, status, client_id) VALUES (%s, %s, %s, 'running', %s)
           ON CONFLICT (thread_id) DO UPDATE
           SET file_name = EXCLUDED.file_name, source = EXCLUDED.source, status = 'running',
               client_id = EXCLUDED.client_id, updated_at = now()""",
        (thread_id, file_name, source, client_id),
    )


def list_clients() -> list[dict]:
    """Every client: [{"client_id", "name"}], by name."""
    return _execute("SELECT client_id, name FROM clients ORDER BY name")


def update_run(thread_id: str, **fields) -> None:
    """Sets the given columns on a run, e.g. update_run(tid, status="needs rework", summary={...}).

    **fields collects the keyword arguments into a dict. The SQL is built from the column names
    (checked against RUN_COLUMNS above, so only known names get into it); the values go as parameters."""
    unknown = set(fields) - RUN_COLUMNS
    if unknown:
        raise ValueError(f"Unknown run fields: {unknown}")
    extra = [c for c in fields if c != "file_name"]
    columns = ["thread_id", "file_name", *extra]
    params = [thread_id, fields.get("file_name", ""), *[_value(c, fields[c]) for c in extra]]
    # EXCLUDED = the row we tried to insert; on conflict, copy its values into the existing row
    updates = [f"{c} = EXCLUDED.{c}" for c in fields] + ["updated_at = now()"]
    _execute(
        f"""INSERT INTO runs ({', '.join(columns)}) VALUES ({', '.join(['%s'] * len(columns))})
            ON CONFLICT (thread_id) DO UPDATE SET {', '.join(updates)}""",
        params,
    )


def list_runs(limit: int = 20) -> list[dict]:
    """The app sidebar's "Past reviews": newest app runs first."""
    return _execute(
        """SELECT thread_id, file_name, status, doc_type, created_at, updated_at FROM runs
           WHERE source = 'app' ORDER BY created_at DESC LIMIT %s""",
        (limit,),
    )


def get_run(thread_id: str) -> dict | None:
    rows = _execute("SELECT * FROM runs WHERE thread_id = %s", (thread_id,))
    return rows[0] if rows else None


# ---------- feedback and corrections ----------

# Column lists in a fixed order, used to build INSERT statements for these tables
FEEDBACK_COLUMNS = ["source", "thread_id", "file_name", "doc_type", "precheck_id", "requirement", "query", "retrieved",
                    "llm_verdict", "llm_reason", "evidence_quote", "rating", "correct_verdict", "assessor_reason",
                    "cause", "correct_passage", "decided_by", "decided_role", "approved_by"]
CORRECTION_COLUMNS = ["thread_id", "doc_type", "precheck_id", "llm_verdict", "llm_reason", "correct_verdict",
                      "assessor_reason", "cause", "evidence"]


def insert_feedback(rows: list[dict]) -> None:
    """Inserts feedback rows (and a correction for each real 👎). Rows may carry their own created_at.
    source: "assessor" (default) or "demo"; demo 👎 never become corrections."""
    if not rows:
        return
    rows = [{**r, "source": r.get("source") or "assessor"} for r in rows]
    _insert("feedback", FEEDBACK_COLUMNS, rows)
    downs = [r for r in rows if r["rating"] == "down" and r["source"] != "demo"]
    if downs:
        _insert("corrections", CORRECTION_COLUMNS, downs)


def _insert(table: str, columns: list[str], rows: list[dict]) -> None:
    """Inserts many rows in one go. Each row dict may have more keys than the table; only `columns` are used."""
    cols = [*columns, "created_at"]
    _execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})",
             [[_value(c, r.get(c)) for c in columns] + [r.get("created_at") or _now()] for r in rows], many=True)


def _correction_evidence(result: dict) -> str | None:
    """The agent's quote, else the top retrieved chunk, at most 600 characters (enough to recognise the situation)."""
    text = result.get("evidence_quote") or next((h["text"] for h in result.get("retrieved") or []), None)
    return text[:600] if text else None


def save_feedback(thread_id: str, file_name: str, doc_type: str, results: list[dict], review: list[dict]) -> None:
    """One feedback row per rated check: the agent's answer (verdict, reason, quote, retrieved chunks)
    next to the assessor's rating. Keeping both side by side is what makes the rows useful later."""
    by_id = {r["precheck_id"]: r for r in results}
    rows = []
    for rating in review:
        result = by_id[rating["precheck_id"]]
        rows.append({
            "thread_id": thread_id,
            "file_name": file_name,
            "doc_type": doc_type,
            "precheck_id": result["precheck_id"],
            "requirement": result["requirement"],
            "query": result["retrieval_query"],
            "retrieved": result["retrieved"],  # what the retriever returned for this check
            "llm_verdict": result["verdict"],
            "llm_reason": result["reason"],
            "evidence_quote": result["evidence_quote"],
            "rating": rating["rating"],  # "up" / "down"
            "correct_verdict": rating.get("correct_verdict"),
            "assessor_reason": rating.get("reason"),
            "cause": rating.get("cause"),  # wrong_chunks / wrong_judgement / bad_text / unclear_check
            "correct_passage": rating.get("correct_passage"),  # chunk the assessor picked, if any
            "decided_by": rating.get("decided_by"),  # who rated it, and their role (components/auth.py)
            "decided_role": rating.get("decided_role"),
            "approved_by": rating.get("approved_by"),  # the lead who approved a fail -> pass override
            # corrections only: what the agent was looking at (its quote, else the top retrieved chunk), so a
            # later review can be shown the corrections whose evidence looks like its own
            "evidence": _correction_evidence(result),
        })
    insert_feedback(rows)


def recent_corrections(precheck_ids: list[str]) -> dict[str, list[dict]]:
    """The newest CORRECTIONS_POOL corrections for each check, newest first, as {precheck_id: [rows]}.
    run_precheck picks the few that go into its prompt (agent/nodes._pick_corrections).

    row_number() OVER (PARTITION BY precheck_id ORDER BY created_at DESC) numbers each check's rows
    1, 2, 3, ... from newest to oldest, so "n <= 50" keeps the 50 newest per check, all in one query.
    = ANY(%s) matches any id in the list."""
    rows = _execute(
        f"""SELECT id, {', '.join(CORRECTION_COLUMNS)}, created_at FROM (
                SELECT *, row_number() OVER (PARTITION BY precheck_id ORDER BY created_at DESC) AS n
                FROM corrections WHERE precheck_id = ANY(%s)) recent
            WHERE n <= %s ORDER BY precheck_id, created_at DESC, id DESC""",
        (list(precheck_ids), CORRECTIONS_POOL),
    )
    found = {precheck_id: [] for precheck_id in precheck_ids}  # every check gets a list, even if empty
    for row in rows:
        found[row["precheck_id"]].append(row)
    return found


def all_corrections() -> list[dict]:
    """Every correction (for vector_store.sync_corrections, which embeds new ones and drops deleted ones)."""
    return _execute(f"SELECT id, {', '.join(CORRECTION_COLUMNS)}, created_at FROM corrections")


def thumbs_down_by_cause() -> dict[str, int]:
    """The sidebar's "👎 by cause": how many 👎 per cause, e.g. {"wrong_chunks": 3, "wrong_judgement": 1}."""
    rows = _execute("SELECT cause, count(*) AS n FROM feedback WHERE rating = 'down' AND source <> 'demo' "
                    "GROUP BY cause ORDER BY n DESC")
    return {row["cause"] or "not given": row["n"] for row in rows}


def feedback_rows() -> list[dict]:
    """Rows stage 2 can learn from (finetune/build_golden.py): 👍, 👎 'wrong passages', and 👎 whose
    thumbs-down analysis recommended a training pair that a person approved. Demo rows never."""
    return _execute(
        """SELECT * FROM feedback
           WHERE source <> 'demo'
             AND (rating = 'up'
                  OR (rating = 'down' AND cause = 'wrong_chunks')
                  OR id IN (SELECT feedback_id FROM thumbs_down_analyses
                            WHERE fix_type = 'add_training_pair' AND status = 'approved'))""")


def feedback_for(thread_id: str) -> list[dict]:
    """The assessor's ratings for one review, with the thumbs-down analysis of each 👎 if there is one.
    Sensitive (internal quality control): served over MCP only to tokens with the feedback scope."""
    return _execute(
        """SELECT f.precheck_id, f.rating, f.llm_verdict, f.correct_verdict, f.assessor_reason, f.cause, f.source,
                  f.created_at, a.justified, a.root_cause, a.fix_type, a.status AS analysis_status
           FROM feedback f LEFT JOIN thumbs_down_analyses a ON a.feedback_id = f.id
           WHERE f.thread_id = %s
           ORDER BY f.precheck_id, f.id""",
        (thread_id,),
    )


# ---------- thumbs-down analysis (agent/thumbs_down_analysis.py) ----------

def downvotes_for(day) -> list[dict]:
    """Every 👎 given on that day (a date), with what the agent answered and what the assessor said."""
    return _execute("SELECT * FROM feedback WHERE rating = 'down' AND created_at::date = %s ORDER BY id", (day,))


def save_thumbs_down_analysis(feedback: dict, day, result: dict) -> None:
    """Stores (or, for a rerun, replaces) the analysis of one 👎. A rerun resets the approval status."""
    fix = result["recommended_fix"]
    _execute(
        """INSERT INTO thumbs_down_analyses
               (feedback_id, analysed_for, thread_id, file_name, precheck_id, justified, root_cause, why_llm_answered,
                evidence, right_passage, fix_type, fix_details, fix_proposed_text, confidence, analysis)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (feedback_id) DO UPDATE SET
               analysed_for = EXCLUDED.analysed_for, justified = EXCLUDED.justified, root_cause = EXCLUDED.root_cause,
               why_llm_answered = EXCLUDED.why_llm_answered, evidence = EXCLUDED.evidence,
               right_passage = EXCLUDED.right_passage, fix_type = EXCLUDED.fix_type, fix_details = EXCLUDED.fix_details,
               fix_proposed_text = EXCLUDED.fix_proposed_text, confidence = EXCLUDED.confidence,
               analysis = EXCLUDED.analysis, status = 'proposed', decided_by = NULL, decided_at = NULL,
               created_at = now()""",
        (feedback["id"], day, feedback["thread_id"], feedback["file_name"], feedback["precheck_id"],
         result["thumbs_down_justified"], result["root_cause"], result["why_llm_answered"], result["evidence"],
         result.get("right_passage_chunk_id"), fix["type"], fix["details"], fix.get("proposed_text"),
         result["confidence"], Jsonb(result)),
    )


def thumbs_down_analyses(day=None, status: str | None = None) -> list[dict]:
    """Analyses joined with their 👎 (what the assessor and the agent said), newest day first."""
    where, params = [], []
    if day:
        where.append("a.analysed_for = %s"); params.append(day)
    if status:
        where.append("a.status = %s"); params.append(status)
    return _execute(
        f"""SELECT a.*, f.llm_verdict, f.llm_reason, f.correct_verdict, f.assessor_reason, f.cause AS assessor_cause,
                   f.query, f.source, f.doc_type
            FROM thumbs_down_analyses a JOIN feedback f ON f.id = a.feedback_id
            {'WHERE ' + ' AND '.join(where) if where else ''}
            ORDER BY a.analysed_for DESC, a.feedback_id""",
        params,
    )


def get_thumbs_down_analysis(analysis_id: int) -> dict | None:
    """One analysis joined with its 👎 (what the assessor and the agent said), or None."""
    rows = _execute(
        """SELECT a.*, f.llm_verdict, f.llm_reason, f.correct_verdict, f.assessor_reason, f.cause AS assessor_cause,
                  f.source, f.doc_type
           FROM thumbs_down_analyses a JOIN feedback f ON f.id = a.feedback_id
           WHERE a.id = %s""",
        (analysis_id,),
    )
    return rows[0] if rows else None


def set_jira_ticket(analysis_id: int, key: str, url: str) -> None:
    """Remembers the Jira ticket made for an analysis, so asking again returns it instead of a duplicate."""
    _execute("UPDATE thumbs_down_analyses SET jira_key = %s, jira_url = %s WHERE id = %s", (key, url, analysis_id))


# ---------- analytics dashboard (pages/analytics.py) ----------

def pin_chart(title: str, question: str, query: str, chart: dict, scope: list[str] | None = None) -> None:
    """Saves a chart to the dashboard. The SQL is stored already checked, and re-checked when it's run.
    scope: the pinner's clients (None = all); only users whose scope covers it see the pin (auth.covers)."""
    _execute("INSERT INTO dashboard_charts (title, question, sql, chart, scope) VALUES (%s, %s, %s, %s, %s)",
             (title, question, query, Jsonb(chart), scope))


def dashboard_charts() -> list[dict]:
    return _execute("SELECT * FROM dashboard_charts ORDER BY created_at")


def unpin_chart(chart_id: int) -> None:
    _execute("DELETE FROM dashboard_charts WHERE id = %s", (chart_id,))


# ---------- saved analytics insights (agent/analytics.py) ----------

def save_insight(question: str, query: str, columns: list, rows: list, report: dict,
                 scope: list[str] | None = None) -> dict:
    """Stores an insight with the data it was made from. Returns the row (id, created_at).
    scope: the saver's clients (None = all): its rows came from them, so only users covering them see it."""
    return _execute("INSERT INTO analytics_insights (question, sql, columns, rows, report, scope) "
                    "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, created_at",
                    (question, query, Jsonb(columns), Jsonb(rows), Jsonb(report), scope))[0]


def get_insights(ids: list[int]) -> list[dict]:
    """Saved insights by id, in the order of `ids` (e.g. best search match first)."""
    if not ids:
        return []
    rows = {r["id"]: r for r in _execute("SELECT * FROM analytics_insights WHERE id = ANY(%s)", (list(ids),))}
    return [rows[i] for i in ids if i in rows]


def delete_insight(insight_id: int) -> None:
    _execute("DELETE FROM analytics_insights WHERE id = %s", (insight_id,))


def save_playbook_edits(day, edits: list[dict]) -> list[int]:
    """Stores the day's proposed playbook edits (agent/playbook_wiki.py), replacing earlier undecided ones for
    that day, so a rerun of the analysis doesn't pile up duplicates. Returns the new ids."""
    _execute("DELETE FROM playbook_edits WHERE day = %s AND status = 'proposed'", (day,))
    return [_execute("INSERT INTO playbook_edits (day, proposal) VALUES (%s, %s) RETURNING id",
                     (day, Jsonb(e, dumps=_dumps)))[0]["id"] for e in edits]


def playbook_edits(day=None, status: str | None = None) -> list[dict]:
    conditions = [(c, v) for c, v in (("day = %s", day), ("status = %s", status)) if v is not None]
    where = (" WHERE " + " AND ".join(c for c, _ in conditions)) if conditions else ""
    return _execute(f"SELECT * FROM playbook_edits{where} ORDER BY id", tuple(v for _, v in conditions))


def get_playbook_edit(edit_id: int) -> dict | None:
    rows = _execute("SELECT * FROM playbook_edits WHERE id = %s", (edit_id,))
    return rows[0] if rows else None


def decide_playbook_edit(edit_id: int, approve: bool, decided_by: str, applied_id: str | None = None) -> dict:
    return _execute("UPDATE playbook_edits SET status = %s, decided_by = %s, decided_at = now(), applied_id = %s "
                    "WHERE id = %s RETURNING *", ("approved" if approve else "rejected", decided_by, applied_id,
                                                  edit_id))[0]


def analysis_days() -> list:
    """The days that have analyses, newest first (for the app's day picker)."""
    return [r["analysed_for"] for r in _execute(
        "SELECT DISTINCT analysed_for FROM thumbs_down_analyses ORDER BY analysed_for DESC")]


def decide_thumbs_down_analysis(analysis_id: int, approve: bool, decided_by: str = "reviewer") -> dict:
    """A person approves or rejects a recommended fix. Approving an add_correction writes the correction
    the agent proposed, so future prompts for that precheck follow it. Returns the updated row."""
    row = _execute("SELECT a.*, f.thread_id AS f_thread, f.doc_type, f.llm_verdict, f.llm_reason, f.correct_verdict, "
                   "f.source FROM thumbs_down_analyses a JOIN feedback f ON f.id = a.feedback_id WHERE a.id = %s",
                   (analysis_id,))[0]
    status = "approved" if approve else "rejected"
    _execute("UPDATE thumbs_down_analyses SET status = %s, decided_by = %s, decided_at = now() WHERE id = %s",
             (status, decided_by, analysis_id))
    if approve and row["fix_type"] == "add_correction" and row["source"] != "demo":
        _insert("corrections", CORRECTION_COLUMNS, [{
            "thread_id": row["thread_id"], "doc_type": row["doc_type"], "precheck_id": row["precheck_id"],
            "llm_verdict": row["llm_verdict"], "llm_reason": row["llm_reason"],
            "correct_verdict": row["correct_verdict"],
            "assessor_reason": row["fix_proposed_text"] or row["fix_details"], "cause": row["root_cause"],
        }])
    if approve and row["fix_type"] == "add_training_pair" and row["right_passage"]:
        # Stage 2 learns from feedback.correct_passage: store the passage the analysis found (its text is
        # read from the vector store's table; the id format is the one components/vector_store.py uses)
        chunk = _execute("SELECT document, cmetadata FROM langchain_pg_embedding WHERE id = %s",
                         (f"{EMBED_BACKEND}:{row['thread_id']}:{row['right_passage']}",))
        if chunk:
            passage = {"chunk_id": row["right_passage"], "location": chunk[0]["cmetadata"].get("location"),
                       "text": chunk[0]["document"]}
            _execute("UPDATE feedback SET correct_passage = %s WHERE id = %s AND correct_passage IS NULL",
                     (Jsonb(passage), row["feedback_id"]))
    return {**row, "status": status}


# ---------- evaluation runs (scripts/run_samples.py) ----------

def record_eval_run(totals: dict, subset: bool, sample_set: str = "main", llm_model: str | None = None) -> None:
    """One row per run_samples.py run, for the Grafana evaluation dashboard and the release gate."""
    _execute(
        """INSERT INTO eval_runs (embed_backend, search_type, subset, documents, checks, doc_type_accuracy,
                                  verdict_agreement, retrieval_hit_rate, totals, sample_set, llm_model)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
        (totals.get("embed_backend"), totals.get("search_type"), subset, totals.get("documents"), totals.get("checks"),
         totals.get("doc_type_accuracy"), totals.get("verdict_agreement"), totals.get("retrieval_hit_rate"),
         Jsonb(totals, dumps=_dumps), sample_set, llm_model),
    )


# ---------- the request trail and token usage (docker/init.sql: requests, job_attempts, llm_calls) ----------
# Writes here must never break a review: callers wrap them (or use the helpers in components/request_context.py)

def record_request(request_id: str, *, kind: str, source: str, thread_id: str | None = None, user_name: str | None = None,
                   role: str | None = None, route: str | None = None) -> None:
    """A request has come in. finish_request() adds its outcome; a second record with the same id is ignored."""
    _execute("""INSERT INTO requests (request_id, kind, source, thread_id, user_name, role, route)
                VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (request_id) DO NOTHING""",
             (request_id, kind, source, thread_id, user_name, role, route))


def finish_request(request_id: str, *, http_status: int | None = None, duration_ms: int | None = None,
                   error: str | None = None, thread_id: str | None = None, kind: str | None = None) -> None:
    """The request's outcome. thread_id / kind fill in what was only known afterwards (a new review's id)."""
    _execute("""UPDATE requests SET http_status = %s, duration_ms = %s, error = %s,
                       thread_id = COALESCE(thread_id, %s), kind = COALESCE(%s, kind)
                WHERE request_id = %s""", (http_status, duration_ms, error, thread_id, kind, request_id))


def start_attempt(*, request_id: str | None, thread_id: str, job_id: str | None, kind: str, attempt: int | None,
                  worker: str | None) -> int:
    rows = _execute("""INSERT INTO job_attempts (request_id, thread_id, job_id, kind, attempt, worker, outcome)
                       VALUES (%s, %s, %s, %s, %s, %s, 'running') RETURNING id""",
                    (request_id, thread_id, job_id, kind, attempt, worker))
    return rows[0]["id"]


def finish_attempt(attempt_id: int, outcome: str, error: str | None = None) -> None:
    _execute("UPDATE job_attempts SET finished_at = now(), outcome = %s, error = %s WHERE id = %s",
             (outcome, error, attempt_id))


def record_llm_call(*, request_id: str | None, thread_id: str | None, source: str | None, node: str | None,
                    model: str, input_tokens: int, output_tokens: int, latency_ms: int | None,
                    outcome: str = "ok", error: str | None = None) -> None:
    _execute("""INSERT INTO llm_calls (request_id, thread_id, source, node, model, input_tokens, output_tokens,
                                       latency_ms, outcome, error)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
             (request_id, thread_id, source, node, model, input_tokens, output_tokens, latency_ms, outcome, error))


def review_usage(thread_id: str) -> list[dict]:
    """Tokens (and cost, where the model has a price) per model for one review, including its chat (the chat's
    calls are recorded under the review's id: run_config's session_id)."""
    return _execute("SELECT * FROM review_usage WHERE thread_id = %s ORDER BY model", (thread_id,))


def review_trail(thread_id: str) -> list[dict]:
    """Everything that happened to one review, oldest first: its requests, the worker's attempts, every LLM call
    and every guardrail decision. Each event has "at", "what" (request / attempt / llm_call / guardrail),
    "request_id" and its own details. The review's chat is part of the review (recorded under its id)."""
    events = []
    for r in _execute("SELECT * FROM requests WHERE thread_id = %s", (thread_id,)):
        events.append({"at": r["created_at"], "what": "request", **r})
    for a in _execute("SELECT * FROM job_attempts WHERE thread_id = %s", (thread_id,)):
        events.append({"at": a["started_at"], "what": "attempt", **a})
    for c in _execute("SELECT * FROM llm_calls WHERE thread_id = %s", (thread_id,)):
        events.append({"at": c["created_at"], "what": "llm_call", **c})
    for g in _execute("SELECT * FROM guardrail_events WHERE thread_id = %s", (thread_id,)):
        events.append({"at": g["created_at"], "what": "guardrail", **g})
    order = {"request": 0, "attempt": 1, "guardrail": 2, "llm_call": 3}  # same instant: the cause first
    return sorted(events, key=lambda e: (e["at"], order[e["what"]]))


def counts() -> dict[str, int]:
    """Row count per table (handy for checks and tests)."""
    return {t: _execute(f"SELECT count(*) AS n FROM {t}")[0]["n"] for t in ("runs", "feedback", "corrections")}
