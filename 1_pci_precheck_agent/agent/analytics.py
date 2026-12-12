"""Text-to-SQL analytics: a question in plain words -> a checked, read-only SQL query -> rows + a chart spec.

Used by the Analytics page (pages/analytics.py) and, without the LLM part, by the MCP tool run_analytics_sql
(there the CLIENT's LLM writes the SQL; this module only checks and runs it).

The LLM writes the SQL, so it's treated as untrusted input. Four guards, each enough on its own for most
mistakes, together for the rest:
    1. Only views: the analytics schema (docker/analytics.sql) exposes verdicts and metadata, never evidence
       text, assessor feedback or internal tables.
    2. The SQL check (validate_sql, with sqlglot, a real SQL parser, not a regex): exactly one SELECT, only the
       analytics views, no dangerous functions, a row limit added.
    3. The database user analytics_reader (scripts/setup_analytics_reader.py): can SELECT the views and
       nothing else, read-only transactions, 5-second timeout. It holds even if the check above had a gap.
    4. Row-level security: which clients' rows a user may see. The LLM, the prompt and the SQL check can't
       enforce "this user sees only client A" (a question can simply ask for client B), so Postgres does:
       run_sql sets the caller's client list as a setting of the transaction, and a policy on `runs` returns
       only those clients' rows (docker/analytics.sql). Every caller must pass `scope` (no default).
       What it rests on: only run_sql sets that setting, and the checked SQL can't change it (validate_sql
       refuses SET, set_config and current_setting). run_sql also reads it back after the query and throws the
       rows away if it changed. Small groups inside a scope aren't hidden (TODO: small aggregates).

Compared with LangChain's SQLDatabaseToolkit / create_sql_agent (the usual "analytics agent" pattern), and why
this design fits better here:
    - The toolkit lists every table to the LLM (sql_db_list_tables, sql_db_schema) and runs its SQL with the
      app's own database rights. One cleverly worded question ("show the evidence quotes", "list the assessor
      feedback") can then read client document text or internal notes: exactly the kind of internal-data leak a
      red-team exercise finds in a chat assistant.
    - Here the LLM only ever sees the analytics views (verdicts and metadata; never evidence text, feedback or
      embeddings), its SQL is parsed and refused unless it's one SELECT on those views, and it runs as a user
      that can't read anything else and can't write. Three independent layers: each stops the leak on its own.
    - The toolkit's agent loop (list tables -> read schema -> query -> fix) costs several LLM calls per question;
      here the schema text is in the prompt and a refused query gets one retry with the reason.
    - Numbers the LLM writes in insights are checked against the rows (unverified_numbers), which the toolkit
      doesn't do at all.
"""

import bisect
import datetime
import decimal
import json
import os
import re
from typing import Literal

import psycopg
from psycopg.conninfo import make_conninfo
import sqlglot
from pydantic import BaseModel, Field
from sqlglot import exp

from components.client_scope import ALL_CLIENTS, Scope, covers, scope_to_list
from config import ANALYTICS_MAX_ROWS, ANALYTICS_READER

VIEWS = {"reviews", "check_results", "eval_runs"}

# What the LLM (ours, or an MCP client's via the resource precheck://analytics/schema) knows about the data
SCHEMA_DOC = """PostgreSQL views in schema `analytics` (read-only). Use only these.

analytics.reviews: one row per evidence review
  thread_id TEXT (review id), file_name TEXT, source TEXT ('app' = real uploads, 'run_samples' = evaluation runs,
  others = tests), status TEXT ('needs rework', 'ready for assessor', 'awaiting review', 'unreadable',
  'unsupported', 'running'), doc_type TEXT ('information_security_policy', 'incident_response_plan',
  'penetration_test_report', 'security_awareness_training', 'unsupported', NULL), created_at TIMESTAMPTZ,
  checks_passed INT, checks_failed INT, checks_insufficient INT, client_id TEXT (whose evidence, e.g.
  'bluepeak'; NULL for evaluation runs and older reviews)

analytics.check_results: one row per precheck of a review
  thread_id TEXT, source TEXT, doc_type TEXT, created_at TIMESTAMPTZ, client_id TEXT, precheck_id TEXT (e.g. 'ISP-02',
  'IRP-01', 'GEN-APPROVAL'), title TEXT, requirement TEXT (PCI DSS number, e.g. '12.10.1'),
  agent_verdict TEXT ('pass', 'fail', 'insufficient'), final_verdict TEXT (after the assessor's review, same
  values), evidence_verified BOOLEAN (the quoted evidence was found in the document)

analytics.eval_runs: one row per evaluation run
  id BIGINT, run_at TIMESTAMPTZ, embed_backend TEXT, search_type TEXT, subset BOOLEAN, documents INT,
  checks INT, doc_type_accuracy REAL (0-1), verdict_agreement REAL (0-1), retrieval_hit_rate REAL (0-1),
  sample_set TEXT ('main' = the standard samples, 'hard' = the harder realistic set), llm_model TEXT

Rules: one SELECT statement (CTEs allowed). No other schemas or tables. A LIMIT is added if missing.
Only the clients the caller may see are in reviews and check_results: there's no need to filter by client
for access."""

# Statements and clauses that write, change the schema or lock: refused anywhere in the tree
_FORBIDDEN_NODES = tuple(getattr(exp, name) for name in (
    "Insert", "Update", "Delete", "Merge", "Drop", "Create", "Alter", "AlterTable", "Command",
    "Into", "Lock", "Copy", "TruncateTable", "Grant", "Set", "Transaction", "Commit", "Rollback",
) if hasattr(exp, name))
# Functions that read files, call other databases, change settings or stall the server
_FORBIDDEN_FUNCTIONS = {"dblink", "lo_import", "lo_export", "set_config", "current_setting", "query_to_xml",
                        "query_to_xml_and_xmlschema", "table_to_xml", "copy", "txid_current"}


def validate_sql(query: str) -> str:
    """Returns the query, normalised and with a LIMIT, if it's one safe SELECT on the analytics views.
    Raises ValueError with the reason otherwise (shown to the LLM so it can fix its query)."""
    try:
        statements = [s for s in sqlglot.parse(query, read="postgres") if s is not None]
    except sqlglot.errors.ParseError as e:
        raise ValueError(f"Not valid SQL: {str(e).splitlines()[0]}") from e
    if len(statements) != 1:
        raise ValueError(f"Exactly one statement is allowed, got {len(statements)}.")
    tree = statements[0]
    if not isinstance(tree, exp.Query):  # SELECT, or UNION / INTERSECT / EXCEPT of SELECTs
        raise ValueError(f"Only SELECT queries are allowed, not {tree.key.upper()}.")
    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise ValueError(f"{node.key.upper()} is not allowed: read-only queries only.")

    ctes = {cte.alias_or_name.lower() for cte in tree.find_all(exp.CTE)}
    for table in tree.find_all(exp.Table):
        name, schema = table.name.lower(), (table.db or "").lower()
        if not name:  # a table function such as generate_series(...)
            raise ValueError("Table functions are not allowed; query the analytics views.")
        if name in ctes and not schema:
            continue  # a CTE defined in this query
        if schema not in ("", "analytics") or name not in VIEWS or table.catalog:
            raise ValueError(f"Table {table.sql()} is not allowed. Use only: "
                             f"{', '.join('analytics.' + v for v in sorted(VIEWS))}.")

    for func in tree.find_all(exp.Func):
        fname = (func.name if isinstance(func, exp.Anonymous) else func.sql_name()).lower()
        if fname.startswith("pg_") or fname in _FORBIDDEN_FUNCTIONS:
            raise ValueError(f"Function {fname} is not allowed.")

    # A row limit: added if missing, lowered if above the maximum
    limit = tree.args.get("limit")
    current = limit.expression if limit is not None else None
    if current is None or not (isinstance(current, exp.Literal) and int(current.this) <= ANALYTICS_MAX_ROWS):
        tree = tree.limit(ANALYTICS_MAX_ROWS)
    return tree.sql(dialect="postgres")


def _reader_conninfo() -> str:
    """Connection settings for the read-only analytics_reader user (same server and database as the app)."""
    return make_conninfo(
        host=os.getenv("POSTGRES_HOST", "localhost"), port=os.getenv("POSTGRES_PORT", "5432"),
        dbname=os.getenv("POSTGRES_DB", "pci_precheck"), user=ANALYTICS_READER,
        password=os.getenv("ANALYTICS_READER_PASSWORD", ""), connect_timeout=10)


def _jsonable(value):
    """Database values as plain JSON types (for the MCP tool's structured output and the page's table)."""
    if isinstance(value, decimal.Decimal):
        return float(value)
    if isinstance(value, (datetime.date, datetime.datetime)):
        return value.isoformat()
    return value


_CLIENT_ID = re.compile(r"^[A-Za-z0-9_.-]+$")  # ids are joined with commas into the setting: no commas in them


def scope_settings(scope: Scope) -> tuple[str, str]:
    """(app.clients, app.all_clients) for a scope: the values the policy in docker/analytics.sql reads."""
    if scope is ALL_CLIENTS:
        return "", "on"
    bad = [c for c in scope if not _CLIENT_ID.match(c)]
    if bad:
        raise ValueError(f"Not a valid client id: {bad[0]!r}")
    return ",".join(sorted(scope)), "off"


def _execute_scoped(cur, checked: str, scope: Scope) -> tuple[list[str], list[list]]:
    """Sets the scope for this transaction, runs the (already checked) query, then checks the scope wasn't
    changed while it ran. Separate from run_sql so the test can give it a query validate_sql would refuse."""
    expected = scope_settings(scope)
    # set_config(..., true) = SET LOCAL: it ends with the transaction. Parameters, never string formatting
    cur.execute("SELECT set_config('app.clients', %s, true), set_config('app.all_clients', %s, true)", expected)
    cur.execute(checked)
    columns = [c.name for c in cur.description]
    rows = [[_jsonable(v) for v in row] for row in cur.fetchall()]
    cur.execute("SELECT current_setting('app.clients', true), current_setting('app.all_clients', true)")
    if tuple(cur.fetchone()) != expected:
        raise PermissionError("The query changed its own client scope; its rows were discarded.")
    return columns, rows


def run_sql(query: str, *, scope: Scope) -> dict:
    """Checks the query, then runs it as analytics_reader in a read-only transaction, seeing only the clients
    in `scope` (a set of client ids, or auth.ALL_CLIENTS). There's no default on purpose: every caller decides.
    Returns {"sql": the query as run, "columns": [...], "rows": [[...], ...]}."""
    checked = validate_sql(query)
    # A separate connection per query (not the app's pool): the app's user can write, this one can't
    with psycopg.connect(_reader_conninfo()) as conn:
        conn.read_only = True  # BEGIN READ ONLY, on top of the user's own read-only default
        with conn.cursor() as cur:
            cur.execute("SET LOCAL statement_timeout = '5s'")
            columns, rows = _execute_scoped(cur, checked, scope)
        conn.rollback()  # nothing to keep: a read-only transaction
    return {"sql": checked, "columns": columns, "rows": rows}


# ---------- question -> SQL + chart (the Analytics page) ----------

class ChartSpec(BaseModel):
    type: Literal["bar", "line", "pie", "table"] = Field(
        description="bar: compare categories; line: a trend over time; pie: shares of a whole (few slices); "
                    "table: when no chart fits")
    x: str | None = Field(None, description="Result column for the x axis (or the pie's labels)")
    y: str | None = Field(None, description="Result column with the numbers (the pie's values)")
    color: str | None = Field(None, description="Optional result column to split bars or lines by")
    title: str = Field(description="A short chart title")


class AnalyticsQuery(BaseModel):
    sql: str = Field(description="One PostgreSQL SELECT over the analytics views")
    chart: ChartSpec
    explanation: str = Field(description="One or two sentences: what the query counts and how to read it")


def _prompt(question: str, error: str | None, previous_sql: str | None) -> str:
    retry = (f"\nYour previous query failed.\nQuery: {previous_sql}\nError: {error}\nWrite a corrected query.\n"
             if error else "")
    return (f"You write PostgreSQL for an analytics dashboard of a PCI DSS evidence precheck agent.\n\n{SCHEMA_DOC}\n\n"
            "Give columns readable aliases. For trends, group by date_trunc('day' or 'week', created_at). "
            "Unless the user asks otherwise, count only real reviews (source = 'app') and evaluation runs "
            "(source = 'run_samples'), not tests. Pick the chart that answers the question best; x and y must "
            f"be column names of your result.\n{retry}\nQuestion: {question}")


def answer(question: str, *, scope: Scope) -> dict:
    """Question -> SQL + chart spec (LLM) -> checked, read-only run over the clients in `scope`. One retry with
    the error if it fails. Returns {"question", "sql", "columns", "rows", "chart", "explanation"}; raises
    ValueError if both fail."""
    from agent.llm import ask_structured  # imported here: it creates the LLM, which the MCP server never needs

    error = previous = None
    for _ in range(2):
        plan = ask_structured(AnalyticsQuery, _prompt(question, error, previous))
        try:
            result = run_sql(plan.sql, scope=scope)
            return {"question": question, **result, "chart": plan.chart.model_dump(), "explanation": plan.explanation}
        except (ValueError, psycopg.Error) as e:  # refused by the check, or a SQL error from Postgres
            error, previous = str(e).splitlines()[0], plan.sql
    raise ValueError(f"Couldn't answer with a valid query: {error}")


# ---------- insights: what the result says, in plain words, with every number checked ----------
# An LLM summarising numbers sometimes invents one or gets a percentage wrong. So the LLM writes the findings,
# and code checks every number in them against the data: a value, a column total, a row count, a percentage of
# two of those, or the difference of two of them. A finding with a number that can't be derived is marked
# unverified and shown apart. This catches invented and miscomputed numbers, not every wrong conclusion.

INSIGHT_ROWS = 100  # rows the LLM sees (a result can have up to 500; totals are computed over all of them)
EARLIER_ROWS = 50


class InsightReport(BaseModel):
    headline: str = Field(description="The main takeaway in one short sentence, no numbers")
    findings: list[str] = Field(description="2 to 5 findings, one sentence each, citing the numbers that back "
                                            "them (counts or percentages from the data)")
    caveats: list[str] = Field(description="What the data can't show or why it may mislead (e.g. few reviews, "
                                           "test data, one week only). Empty if none")


_NUMBER = re.compile(r"(?<![\w.\-/:])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w\-/:]|\.\d)(\s*(?:%|percent(?:age points?)?|per cent|points?\b|pp\b))?")
_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")


def numbers_in(text: str) -> list[tuple[float, int, bool]]:
    """The numbers a sentence states: (value, decimals as written, is a percentage). Ids and versions such as
    ISP-02, 12.10.1 or 2026-11-03 aren't numbers here (they're labels), and years are left out."""
    found = []
    for whole, decimals, percent in _NUMBER.findall(text):
        value = float(whole.replace(",", "") + decimals)
        if not percent and not decimals and 1900 <= value <= 2100:
            continue  # a year
        found.append((value, max(len(decimals) - 1, 0), bool(percent)))
    return found


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _derivable(row_sets: list[list[list]]) -> tuple[list[float], list[float]]:
    """(plain numbers, percentages) that can be stated truthfully from these results, sorted.

    Kept deliberately narrow: whole-number percentages of ANY two values would cover almost every number from
    0 to 100, so nothing would ever fail. A percentage must be a value over its column's total or the row count,
    one value over another in the same row (e.g. failed / total), or a 0-1 rate; a difference must be between
    two values of the same column, or two such rates (percentage points)."""
    plain: set[float] = set()
    percents: set[float] = set()
    for rows in row_sets:
        count = float(len(rows))
        plain.add(count)
        columns: dict[int, list[float]] = {}
        for row in rows:
            numbers = [float(v) for v in row if _is_number(v)]
            percents.update(a / b * 100 for a in numbers for b in numbers if b and 0 <= a <= b)  # same row
            for i, v in enumerate(row):
                if _is_number(v):
                    columns.setdefault(i, []).append(float(v))
                elif isinstance(v, str) and (m := _DATE.match(v)):
                    plain.update(float(p) for p in m.groups())  # "3 Nov" may cite a date's day
        for values in columns.values():
            total = sum(values)
            plain.update(values)
            plain.add(total)
            percents.update(v / d * 100 for v in values for d in (total, count) if d and 0 <= v <= d)
            distinct = sorted(set(values))[:300]  # bounds the pairwise work
            plain.update(abs(a - b) for a in distinct for b in distinct)
            rates = [v * 100 for v in distinct if 0 <= v <= 1]  # a rate stored as 0-1, stated as a percentage
            percents.update(rates)
            percents.update(abs(a - b) for a in rates for b in rates)  # a change in percentage points
    return sorted(plain), sorted(percents)


def _close(value: float, decimals: int, candidates: list[float]) -> bool:
    """True if some candidate, rounded to the decimals the sentence used, is the stated value."""
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    i = bisect.bisect_left(candidates, value - tolerance)
    return i < len(candidates) and candidates[i] <= value + tolerance


def unverified_numbers(text: str, row_sets: list[list[list]], derivable=None) -> list[str]:
    """The numbers in `text` that can't be derived from the results (empty list = verified)."""
    plain, percents = derivable or _derivable(row_sets)
    return [f"{value:g}{'%' if percent else ''}" for value, decimals, percent in numbers_in(text)
            if not _close(value, decimals, percents if percent else plain)]


def _totals(columns: list[str], rows: list[list]) -> dict:
    return {c: round(sum(r[i] for r in rows if _is_number(r[i])), 4) for i, c in enumerate(columns)
            if rows and any(_is_number(r[i]) for r in rows)}


def insights(result: dict, earlier: list[dict] | None = None) -> dict:
    """What a result says, for a compliance manager: {headline, findings: [{statement, verified, unchecked}],
    caveats, compared_with}. earlier: saved insights on similar questions (earlier_insights), to compare over
    time; their saved rows count as data for the check, so "up from 18% on 3 Nov" is verified too."""
    from agent.llm import ask_structured  # imported here: the MCP server never needs the LLM

    columns, rows = result["columns"], result["rows"]
    data = {"columns": columns, "rows": rows[:INSIGHT_ROWS], "row_count": len(rows),
            "column_totals": _totals(columns, rows)}
    if len(rows) > INSIGHT_ROWS:
        data["note"] = f"only the first {INSIGHT_ROWS} rows are shown; totals are over all {len(rows)}"
    past = [{"date": str(e["created_at"])[:10], "question": e["question"], "columns": e["columns"],
             "rows": e["rows"][:EARLIER_ROWS], "headline": e["report"].get("headline")} for e in earlier or []]
    prompt = (
        "You write short insights for a compliance manager from the result of an analytics query over a PCI DSS "
        "evidence precheck agent's reviews.\n\n"
        f"Question: {result['question']}\nSQL: {result['sql']}\nResult (JSON): {json.dumps(data, default=str)}\n"
        + (f"\nEarlier saved results on similar questions (JSON), to compare over time: "
           f"{json.dumps(past, default=str)}\n" if past else "")
        + "\nRules:\n"
          "- Plain, simple English. Say what stands out: the biggest, the smallest, a clear trend, a big share.\n"
          "- Use ONLY numbers from the data: values, the given totals, the row count, or a percentage you compute "
          "from them (rounded to a whole number). Never estimate or invent a number.\n"
          "- When comparing with an earlier result, name its date and use its numbers only.\n"
          "- No advice about individual clients or documents. Don't guess causes the data doesn't show.\n"
          "- If the data is thin (e.g. fewer than 5 reviews, or mostly evaluation or test runs), say so in caveats.")
    report = ask_structured(InsightReport, prompt)
    row_sets = [rows] + [e["rows"] for e in earlier or []]
    derivable = _derivable(row_sets)
    findings = []
    for statement in report.findings:
        unchecked = unverified_numbers(statement, row_sets, derivable)
        findings.append({"statement": statement, "verified": not unchecked, "unchecked": unchecked})
    return {"headline": report.headline,
            "headline_verified": not unverified_numbers(report.headline, row_sets, derivable),
            "findings": findings, "caveats": report.caveats,
            "compared_with": [{"id": e["id"], "date": str(e["created_at"])[:10]} for e in earlier or []]}


# ---------- saved insights: stored with their data, embedded so similar questions find them ----------
# Deliberately NOT given to the review agent: population statistics ("ISP-02 usually fails") would bias the
# judgement of one client's document, which must rest on that document's own evidence.

def insight_text(question: str, report: dict) -> str:
    """What gets embedded: the question, the headline and the VERIFIED findings only."""
    verified = [f["statement"] for f in report["findings"] if f["verified"]]
    return "\n".join([f"Question: {question}", f"Insight: {report['headline']}", *verified])


def save_insight(result: dict, report: dict, *, scope: Scope) -> int:
    """Stores the insight with its data (table analytics_insights), then embeds its text. Returns its id.
    scope: the saver's, i.e. the clients its rows came from. Only users whose scope covers it see it later."""
    from components import vector_store
    from storage import pg_records as records

    row = records.save_insight(result["question"], result["sql"], result["columns"], result["rows"], report,
                               scope_to_list(scope))
    vector_store.add_insight(row["id"], insight_text(result["question"], report), result["question"],
                             row["created_at"].isoformat(timespec="minutes"))
    return row["id"]


# Measured on realistic questions: the right saved insight scores about 0.70-0.73, other questions about the
# same reviews 0.45-0.64 (everything here sounds alike: checks, verdicts, reviews). So a floor, plus "close to
# the best match", keeps "which checks fail most" from also returning "reviews per document type".
MIN_SCORE = 0.67
NEAR_BEST = 0.06


def earlier_insights(question: str, k: int = 3, min_score: float = MIN_SCORE, *, scope: Scope) -> list[dict]:
    """Saved insights on similar questions that `scope` covers, best match first, each with its "score" (0-1).
    The vector search can't filter by scope (it's in the table, not the embedding's metadata), so it fetches
    more and the table's scope column decides."""
    from components import vector_store
    from storage import pg_records as records

    hits = vector_store.search_insights(question, k * 3, min_score)
    found = {r["id"]: r for r in records.get_insights([i for i, _ in hits])}
    hits = [(i, s) for i, s in hits if i in found and covers(scope, found[i].get("scope"))][:k]
    hits = [(i, s) for i, s in hits if s >= hits[0][1] - NEAR_BEST] if hits else []
    return [{**found[i], "score": s} for i, s in hits]


def delete_insight(insight_id: int, *, scope: Scope) -> None:
    """Deletes a saved insight, if `scope` covers it (PermissionError otherwise)."""
    from components import vector_store
    from storage import pg_records as records

    saved = records.get_insights([insight_id])
    if saved and not covers(scope, saved[0].get("scope")):
        raise PermissionError("This insight was saved for clients you can't see.")
    vector_store.delete_insight(insight_id)
    records.delete_insight(insight_id)
