"""Downloads for the Analytics page: a result as CSV or as an Excel workbook.

Pure functions (bytes in, bytes out, no Streamlit), so they can be tested on their own (scripts/test_analytics.py).
    to_csv(columns, rows)                 one result, UTF-8 with a BOM so Excel shows accents correctly
    to_excel(sheets, about, insights)     one sheet per result, plus "About" (question, SQL, when) and, if there
                                          are any, "Insights" (headline, findings, verified or not, caveats)
"""

import csv
import datetime
import io
import re

import pandas as pd

_BAD_SHEET_CHARS = re.compile(r"[\[\]:*?/\\]")


def to_csv(columns: list[str], rows: list[list]) -> bytes:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(columns)
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8-sig")  # the BOM tells Excel the file is UTF-8


def sheet_name(name: str, taken: set[str]) -> str:
    """Excel's rules: at most 31 characters, none of []:*?/\\, unique in the workbook (case-insensitive)."""
    base = _BAD_SHEET_CHARS.sub(" ", name or "Sheet").strip()[:31] or "Sheet"
    candidate, n = base, 2
    while candidate.lower() in taken:
        suffix = f" ({n})"
        candidate, n = base[:31 - len(suffix)] + suffix, n + 1
    taken.add(candidate.lower())
    return candidate


def file_stem(title: str) -> str:
    """'Top 5 failing prechecks' -> 'top-5-failing-prechecks-2026-11-27' (for download file names)."""
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "analytics").lower()).strip("-")[:50] or "analytics"
    return f"{slug}-{datetime.date.today().isoformat()}"


def _write(writer: pd.ExcelWriter, name: str, df: pd.DataFrame) -> None:
    df.to_excel(writer, sheet_name=name, index=False)
    sheet = writer.sheets[name]
    for i, column in enumerate(df.columns, start=1):  # column widths that fit the content (capped)
        longest = max([len(str(column))] + [len(str(v)) for v in df[column].head(200)])
        sheet.column_dimensions[sheet.cell(row=1, column=i).column_letter].width = min(max(10, longest + 2), 80)


def insight_rows(report: dict) -> list[list]:
    """An insight report as rows: (part, text, verified)."""
    rows = [["Headline", report.get("headline", ""), ""]]
    rows += [["Finding", f["statement"], "yes" if f.get("verified") else "no"] for f in report.get("findings", [])]
    rows += [["Caveat", c, ""] for c in report.get("caveats", [])]
    return rows


def to_excel(sheets: list[dict], about: list[dict], insights: dict | None = None) -> bytes:
    """sheets: [{"name", "columns", "rows"}]; about: [{"sheet", "question", "sql", ...}] (one row per sheet);
    insights: an insight report (agent/analytics.insights) or None."""
    buffer = io.BytesIO()
    taken: set[str] = set()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        named = []
        for s in sheets:
            name = sheet_name(s["name"], taken)
            named.append(name)
            _write(writer, name, pd.DataFrame(s["rows"], columns=s["columns"]))
        if insights:
            _write(writer, sheet_name("Insights", taken),
                   pd.DataFrame(insight_rows(insights), columns=["part", "text", "verified against the data"]))
        generated = datetime.datetime.now().isoformat(timespec="minutes")
        about_rows = [{"sheet": name, **a, "generated": generated} for name, a in zip(named, about)]
        _write(writer, sheet_name("About", taken), pd.DataFrame(about_rows))
    return buffer.getvalue()
