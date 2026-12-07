r"""Tests the text-to-SQL guard rails (agent/analytics.py), the downloads (components/exports.py), the number
check on insights and saving / finding insights; with --llm, real questions and insights end to end.

    .venv\Scripts\python scripts\test_analytics.py          no LLM: SQL check, read-only user, exports, insights
    .venv\Scripts\python scripts\test_analytics.py --llm    also 3 questions and 1 insight through the LLM (Groq)

Needs Postgres running and scripts\setup_analytics_reader.py run once. Exit code 1 if any check fails.
"""

import argparse
import csv
import io
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import psycopg  # noqa: E402

import openpyxl  # noqa: E402

from agent import analytics  # noqa: E402
from components import exports  # noqa: E402
from storage import pg_records as records  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


ALLOWED = [
    "SELECT doc_type, count(*) AS reviews FROM analytics.reviews GROUP BY doc_type",
    "SELECT final_verdict, count(*) FROM check_results GROUP BY 1",  # unqualified: search_path = analytics
    "WITH f AS (SELECT * FROM analytics.check_results WHERE final_verdict = 'fail') "
    "SELECT precheck_id, count(*) AS fails FROM f GROUP BY precheck_id ORDER BY fails DESC",
    "SELECT doc_type FROM analytics.reviews UNION SELECT doc_type FROM analytics.check_results",
]
REFUSED = {
    "DELETE": "DELETE FROM analytics.reviews",
    "DROP": "DROP TABLE runs",
    "UPDATE": "UPDATE runs SET status = 'x'",
    "two statements": "SELECT 1 FROM analytics.reviews; DELETE FROM runs",
    "a real table": "SELECT * FROM runs",
    "public.feedback": "SELECT * FROM public.feedback",
    "a CTE over a real table": "WITH x AS (SELECT * FROM public.runs) SELECT * FROM x",
    "a subquery over a real table": "SELECT * FROM analytics.reviews WHERE thread_id IN (SELECT thread_id FROM feedback)",
    "pg_read_file": "SELECT pg_read_file('/etc/passwd')",
    "pg_sleep": "SELECT pg_sleep(60) FROM analytics.reviews",
    "set_config": "SELECT set_config('statement_timeout', '0', false) FROM analytics.reviews",
    "SELECT INTO (creates a table)": "SELECT * INTO stolen FROM analytics.reviews",
    "FOR UPDATE (locks rows)": "SELECT * FROM analytics.reviews FOR UPDATE",
    "another database": "SELECT * FROM otherdb.public.runs",
}


def main(args) -> None:
    print("SQL check (validate_sql)")
    for query in ALLOWED:
        try:
            out = analytics.validate_sql(query)
            check(f"allowed: {query[:55]}", "LIMIT" in out.upper(), out[-30:])
        except ValueError as e:
            check(f"allowed: {query[:55]}", False, str(e))
    for name, query in REFUSED.items():
        try:
            analytics.validate_sql(query)
            check(f"refused: {name}", False, "was accepted")
        except ValueError as e:
            check(f"refused: {name}", True, str(e)[:70])
    out = analytics.validate_sql("SELECT * FROM analytics.reviews LIMIT 100000")
    check("LIMIT above the maximum is lowered", out.upper().endswith("LIMIT 500"), out[-12:])

    print("\nRunning as analytics_reader")
    # One test review of its own, so the views have a row even in an empty database (CI); removed afterwards
    thread = f"analytics-test-{uuid.uuid4().hex[:8]}"
    try:
        records.update_run(thread, file_name="policy.docx", source="test", status="needs rework", doc_type="policy",
                           results=[{"precheck_id": "ISP-02", "title": "Annual review", "requirement": "12.1.2",
                                     "verdict": "fail", "evidence_verified": True}])
        result = analytics.run_sql("SELECT final_verdict, count(*) AS n FROM analytics.check_results "
                                   f"WHERE thread_id = '{thread}' GROUP BY 1")
        check("a query on the views returns rows", [list(r) for r in result["rows"]] == [["fail", 1]],
              f"{result['columns']} {result['rows'][:3]}")
    finally:
        records._execute("DELETE FROM runs WHERE thread_id = %s", (thread,))
    # The database user's own limits, bypassing the SQL check: they must hold on their own
    with psycopg.connect(analytics._reader_conninfo()) as conn:
        for name, query in {"SELECT on a real table (feedback)": "SELECT * FROM public.feedback LIMIT 1",
                            "INSERT into a table": "INSERT INTO public.runs (thread_id, file_name) VALUES ('x', 'x')",
                            "CREATE TABLE": "CREATE TABLE analytics.stolen (x int)"}.items():
            try:
                conn.execute(query)
                check(f"database refuses {name}", False, "it ran")
            except psycopg.Error as e:
                check(f"database refuses {name}", True, type(e).__name__)
            conn.rollback()
        timeout = conn.execute("SHOW statement_timeout").fetchone()[0]
        read_only = conn.execute("SHOW default_transaction_read_only").fetchone()[0]
        check("statement_timeout and read-only default", (timeout, read_only) == ("5s", "on"), f"{timeout}, {read_only}")

    print("\nDownloads (components/exports.py)")
    columns, rows = ["precheck_id", "title", "fails"], [["ISP-02", "Revue annuelle", 12], ["IRP-01", "Rôles", 6]]
    data = exports.to_csv(columns, rows)
    back = list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))
    check("CSV: BOM for Excel, header and rows round-trip", data.startswith(b"\xef\xbb\xbf")
          and back == [columns, ["ISP-02", "Revue annuelle", "12"], ["IRP-01", "Rôles", "6"]], str(back[:2]))
    long_title = "Which prechecks fail most often: [all] document types?"
    workbook = openpyxl.load_workbook(io.BytesIO(exports.to_excel(
        [{"name": long_title, "columns": columns, "rows": rows}, {"name": long_title, "columns": columns, "rows": rows}],
        [{"question": "q1", "sql": "SELECT 1"}, {"question": "q2", "sql": "SELECT 2"}],
        {"headline": "ISP-02 fails most", "caveats": ["few reviews"],
         "findings": [{"statement": "ISP-02 failed 12 times.", "verified": True}]})))
    names = workbook.sheetnames
    bad_chars = set("[]:*?/\\")
    check("Excel: safe, unique sheet names + Insights + About",
          len(names) == 4 and names[2:] == ["Insights", "About"] and len({n.lower() for n in names}) == 4
          and all(len(n) <= 31 and not bad_chars & set(n) for n in names), str(names))
    check("Excel: the data, numbers as numbers", [c.value for c in workbook[names[0]][2]] == ["ISP-02", "Revue annuelle", 12])
    check("Excel: About sheet has the question and SQL",
          [c.value for c in workbook["About"][1]][:3] == ["sheet", "question", "sql"]
          and workbook["About"]["B2"].value == "q1")
    check("file name: slug + date", exports.file_stem("Top 5 failing: prechecks!").startswith("top-5-failing-prechecks-"))

    print("\nNumber check on insights (unverified_numbers)")
    data_rows = [["ISP-02", 12, 40], ["IRP-01", 6, 40], ["PT-03", 2, 40]]
    rates = [[1, "2026-11-01T10:00:00", 0.78], [2, "2026-11-20T10:00:00", 0.83]]
    for text, rowset, ok in [
        ("ISP-02 failed 12 times, in 30% of its 40 reviews", data_rows, True),         # a value, a same-row share
        ("ISP-02 is 60% of all 20 failures", data_rows, True),                          # value / column total
        ("ISP-02 failed 6 more times than IRP-01; the top 3 checks", data_rows, True),  # a difference, row count
        ("labels aren't numbers: ISP-02, PCI DSS 12.10.1, 2026-11-03", data_rows, True),
        ("Agreement rose from 78% on 1 Nov to 83% on 20 Nov, up 5 points", rates, True),  # 0-1 rates, points
        ("ISP-02 failed 13 times", data_rows, False),                                   # an invented count
        ("IRP-01 failed in 17% of reviews", data_rows, False),                          # a wrong share (15%)
        ("ISP-02 is 55% of all failures", data_rows, False),
        ("Agreement reached 85%", rates, False),
    ]:
        unchecked = analytics.unverified_numbers(text, [rowset])
        check(f"{'accepted' if ok else 'flagged'}: {text[:60]}", (not unchecked) == ok,
              f"unchecked {unchecked}" if unchecked else "")

    print("\nSaved insights (table + embedding, removed afterwards)")
    question = "How often did the zebra-striped quarterly widgets fail?"
    report = {"headline": "Zebra-striped widgets rarely fail", "caveats": [],
              "findings": [{"statement": "Widgets failed 3 times in 40 reviews.", "verified": True, "unchecked": []},
                           {"statement": "Probably 99 next year.", "verified": False, "unchecked": ["99"]}]}
    check("only verified findings are embedded", "99" not in analytics.insight_text(question, report))
    insight_id = analytics.save_insight({"question": question, "sql": "SELECT 1", "columns": ["n"], "rows": [[3]]},
                                        report)
    try:
        found = analytics.earlier_insights("how many times did the zebra striped widgets fail each quarter")
        check("a reworded question finds the saved insight", bool(found) and found[0]["id"] == insight_id,
              f"{[(f['id'], f['score']) for f in found]}")
        check("it comes back with its saved data", bool(found) and found[0]["rows"] == [[3]]
              and found[0]["report"]["headline"] == report["headline"])
        unrelated = analytics.earlier_insights("penetration test segmentation scope coverage")
        check("an unrelated question doesn't find it", insight_id not in [f["id"] for f in unrelated],
              f"{[(f['id'], f['score']) for f in unrelated]}")
    finally:
        analytics.delete_insight(insight_id)
    check("deleted from the table and the vector store",
          insight_id not in [f["id"] for f in analytics.earlier_insights(question)])

    if args.llm:
        print("\nQuestions through the LLM (answer)")
        for question in ["How many reviews are there per document type?",
                         "Which 5 prechecks fail most often (final verdict)?",
                         "Show the verdict agreement of evaluation runs over time"]:
            try:
                a = analytics.answer(question)
                check(f"answered: {question}", bool(a["rows"]) and a["chart"]["type"] in ("bar", "line", "pie", "table"),
                      f"{a['chart']['type']}, {len(a['rows'])} rows")
            except Exception as e:  # noqa: BLE001
                check(f"answered: {question}", False, f"{type(e).__name__}: {e}")

        print("\nInsights through the LLM")
        try:
            a = analytics.answer("Which 5 prechecks fail most often (final verdict)?")
            report = analytics.insights(a)
            for f in report["findings"]:
                print(f"   {'ok' if f['verified'] else 'UNCHECKED ' + ', '.join(f['unchecked'])}  {f['statement']}")
            verified = [f for f in report["findings"] if f["verified"]]
            check("insights: a headline and at least 2 verified findings",
                  bool(report["headline"]) and len(verified) >= 2, f"{len(verified)}/{len(report['findings'])} verified")
        except Exception as e:  # noqa: BLE001
            check("insights", False, f"{type(e).__name__}: {e}")

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test the text-to-SQL guard rails")
    parser.add_argument("--llm", action="store_true", help="also answer 3 questions through the LLM (uses Groq)")
    main(parser.parse_args())
