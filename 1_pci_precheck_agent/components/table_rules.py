"""Row checks written as settings: each check's `table_rule` in data/prechecks.yaml, run by code over EVERY row.

Why settings and not code per check, and why not SQL written by an LLM:
    - the hard part of a client table is knowing which column is "the completion date" in THIS export; one small
      LLM call answers that (agent/nodes.map_tables), and it never sees all the rows or writes code;
    - the counting is then plain code with a closed set of conditions, tested once (scripts/test_tables.py):
      the same file always gives the same flagged rows, a cell's text can't steer it, and it scales to thousands
      of rows. LLM-written SQL would differ between runs, couldn't be unit-tested, and would need the client's
      data loaded into a database and a sandbox around it;
    - a new simple check is a few lines of YAML, no new Python.

A rule (all keys optional except one of flag_when / latest):
    strict: true            code-flagged rows block a pass (verify_evidence turns it into "insufficient")
    needs: [role, ...]      roles the table must have (else the rule is skipped for that table)
    needs_any: [role, ...]  at least one of these
    rows_where: <cond>      only these rows are checked (e.g. allow rules)
    flag_when: <cond>       a row is flagged when this holds
    latest: {role, older_than_months}   whole-table fact: the newest date in the column is too old
    explain: text           what a flagged row means, for the prompt ("allow rules with an empty comment")

A condition is one of:
    {role: R, is_empty: true}          the cell is blank, "-", "n/a", ...
    {role: R, matches: regex}          case-insensitive search (the regex comes from the catalog, never the LLM)
    {role: R, not_matches: regex}
    {role: R, older_than_months: N}    a date more than N months before today (a cell with no date: no)
    {role: R, older_than_days: N}      (older_than_days: 0 = "already in the past", e.g. an end-of-life date)
    {role: R, within_months: N}        a date in the last N months
    {role: R, is_any: true}            "any", "*", "0.0.0.0/0", ...
    {role: R, port_in: [23, telnet]}   a service cell allowing one of these ports or service names
    {row_matches: regex}               any cell of the row (OCR sometimes shifts a value into the next column)
    {any: [cond, ...]} / {all: [cond, ...]} / {not: cond}
A condition on a role this table doesn't have is false, unless it says `if_unmapped: true`.
"""

import re
from datetime import date

from components import tables as tb

LEAF_OPERATORS = {"is_empty", "matches", "not_matches", "older_than_months", "older_than_days", "within_months",
                  "is_any", "port_in"}
RULE_KEYS = {"strict", "needs", "needs_any", "rows_where", "flag_when", "latest", "explain"}
MAX_FLAGGED_KEPT = 200  # flagged rows kept per table in the result (the prompt shows fewer)


# ---------- Validation (when the catalog is loaded) ----------

def validate_rule(rule: dict, roles: dict, where: str) -> None:
    """Raises ValueError for an unknown key, operator or role, or a regex that doesn't compile."""
    unknown = set(rule) - RULE_KEYS
    if unknown:
        raise ValueError(f"{where}: unknown table_rule keys {sorted(unknown)}")
    if "flag_when" not in rule and "latest" not in rule:
        raise ValueError(f"{where}: a table_rule needs flag_when or latest")
    for role in rule.get("needs", []) + rule.get("needs_any", []):
        if role not in roles:
            raise ValueError(f"{where}: unknown role {role!r}")
    for key in ("rows_where", "flag_when"):
        if key in rule:
            _validate_cond(rule[key], roles, f"{where}.{key}")
    if "latest" in rule:
        latest = rule["latest"]
        if latest.get("role") not in roles or roles[latest["role"]].get("type") != "date":
            raise ValueError(f"{where}.latest: needs a date role")
        if not isinstance(latest.get("older_than_months"), int):
            raise ValueError(f"{where}.latest: needs older_than_months")


def _validate_cond(cond: dict, roles: dict, where: str) -> None:
    if not isinstance(cond, dict):
        raise ValueError(f"{where}: a condition must be a mapping")
    if "any" in cond or "all" in cond:
        for sub in cond.get("any") or cond.get("all"):
            _validate_cond(sub, roles, where)
        return
    if "not" in cond:
        _validate_cond(cond["not"], roles, where)
        return
    if "row_matches" in cond:
        re.compile(cond["row_matches"])
        return
    role = cond.get("role")
    if role not in roles:
        raise ValueError(f"{where}: unknown role {role!r}")
    ops = set(cond) & LEAF_OPERATORS
    extra = set(cond) - LEAF_OPERATORS - {"role", "if_unmapped"}
    if len(ops) != 1 or extra:
        raise ValueError(f"{where}: one operator per condition, from {sorted(LEAF_OPERATORS)} (got {sorted(cond)})")
    op = ops.pop()
    if op in ("matches", "not_matches"):
        re.compile(cond[op])
    if op in ("older_than_months", "older_than_days", "within_months") and roles[role].get("type") != "date":
        raise ValueError(f"{where}: {op} needs a date role, {role!r} isn't one")


# ---------- Mapping check (after the LLM's column mapping) ----------

def check_mapping(table: dict, header_row: int, columns: dict[str, int | None], roles: dict,
                  min_parsed: float = 0.5) -> dict | None:
    """The LLM's column mapping, kept only where the table agrees: the header row and columns exist, and a date
    role's column really holds dates (at least half of its non-empty cells parse). Returns
    {"header_row", "columns": {role: index}, "dropped": {role: why}} or None when the header row is impossible."""
    rows = table["rows"]
    if not isinstance(header_row, int) or not 0 <= header_row < min(len(rows) - 1, 15):
        return None
    width = max(len(r) for r in rows)
    body = [cells for _, cells in tb.data_rows(table, header_row)]
    kept, dropped = {}, {}
    for role, col in columns.items():
        if role not in roles or col is None:
            continue
        if not isinstance(col, int) or not 0 <= col < width:
            dropped[role] = f"column {col} doesn't exist"
            continue
        if roles[role].get("type") == "date":
            values = [r[col] for r in body if col < len(r) and not tb.is_empty(r[col])]
            dayfirst, _ = tb.column_dayfirst(values)
            parsed = sum(1 for v in values if tb.parse_date(v, dayfirst))
            if values and parsed / len(values) < min_parsed:
                dropped[role] = f"only {parsed} of {len(values)} cells in column {col} are dates"
                continue
        kept[role] = col
    return {"header_row": header_row, "columns": kept, "dropped": dropped}


# ---------- Evaluation ----------

class _View:
    """One mapped table: its data rows and how to read a role's cell (dates parsed per column)."""

    def __init__(self, table: dict, tmap: dict, roles: dict, today: date):
        self.table, self.header_row, self.cols, self.today = table, tmap["header_row"], tmap["columns"], today
        self.rows = tb.data_rows(table, self.header_row)
        self.dayfirst, self.ambiguous = {}, []
        for role, col in self.cols.items():
            if roles.get(role, {}).get("type") == "date":
                values = [r[col] for _, r in self.rows if col < len(r)]
                self.dayfirst[role], ambiguous = tb.column_dayfirst(values)
                if ambiguous:
                    self.ambiguous.append(role)

    def cell(self, row: list[str], role: str) -> str:
        col = self.cols[role]
        return row[col] if col < len(row) else ""

    def date(self, row: list[str], role: str) -> date | None:
        return tb.parse_date(self.cell(row, role), self.dayfirst.get(role, True))


def _holds(cond: dict, view: _View, row: list[str]) -> bool:
    if "any" in cond:
        return any(_holds(c, view, row) for c in cond["any"])
    if "all" in cond:
        return all(_holds(c, view, row) for c in cond["all"])
    if "not" in cond:
        return not _holds(cond["not"], view, row)
    if "row_matches" in cond:
        return re.search(cond["row_matches"], " | ".join(row), re.I) is not None
    role = cond["role"]
    if role not in view.cols:
        return bool(cond.get("if_unmapped", False))
    value = view.cell(row, role)
    if "is_empty" in cond:
        return tb.is_empty(value) == bool(cond["is_empty"])
    if "matches" in cond:
        return not tb.is_empty(value) and re.search(cond["matches"], value, re.I) is not None
    if "not_matches" in cond:
        return re.search(cond["not_matches"], value, re.I) is None
    if "is_any" in cond:
        return tb.is_any(value) == bool(cond["is_any"])
    if "port_in" in cond:
        return bool(tb.port_hits(value, cond["port_in"]))
    d = view.date(row, role)
    if d is None:
        return False
    if "older_than_months" in cond:
        return d < tb.add_months(view.today, -cond["older_than_months"])
    if "older_than_days" in cond:
        return (view.today - d).days > cond["older_than_days"]
    if "within_months" in cond:
        return d >= tb.add_months(view.today, -cond["within_months"])
    raise ValueError(f"unknown condition {cond}")


def evaluate(rule: dict, tables: list[dict], maps: dict, roles: dict, today: date | None = None) -> dict | None:
    """Runs one check's rule over every mapped table that has the roles it needs.

    Returns None when no table could be checked (the check then relies on retrieval alone, as before), else
    {"strict", "explain", "rows_checked", "flagged_count", "tables": [{"table_id", "file_name", "location",
    "rows_checked", "flagged": [{"row_no", "text"}], "flagged_count", "columns": {role: header}, "notes"}]}."""
    today = today or tb.today()
    results = []
    for table in tables:
        tmap = maps.get(table["table_id"])
        if not tmap:
            continue
        cols = tmap["columns"]
        if any(r not in cols for r in rule.get("needs", [])):
            continue
        if rule.get("needs_any") and not any(r in cols for r in rule["needs_any"]):
            continue
        view = _View(table, tmap, roles, today)
        rows = [(n, r) for n, r in view.rows if "rows_where" not in rule or _holds(rule["rows_where"], view, r)]
        flagged, notes = [], []
        if "flag_when" in rule:
            flagged = [(n, r) for n, r in rows if _holds(rule["flag_when"], view, r)]
        if "latest" in rule:
            role, months = rule["latest"]["role"], rule["latest"]["older_than_months"]
            dated = [(d, n, r) for n, r in rows if role in cols and (d := view.date(r, role))]
            if not dated:
                notes.append(f"no dates found in the {role} column")
            else:
                newest, n, r = max(dated, key=lambda x: x[0])
                stale = newest < tb.add_months(today, -months)
                notes.append(f"newest {role}: {newest:%Y-%m-%d}" + (f", more than {months} months ago" if stale else ""))
                if stale and (n, r) not in flagged:
                    flagged.append((n, r))
        if view.ambiguous:
            notes.append(f"dates in {', '.join(view.ambiguous)} could be day-first or month-first; read day-first")
        if table.get("truncated_from"):
            notes.append(f"only the first {len(table['rows'])} of {table['truncated_from']} rows were kept")
        head = tb.headers(table, view.header_row)
        results.append({
            "table_id": table["table_id"], "file_name": table["file_name"], "location": table["location"],
            "rows_checked": len(rows), "flagged_count": len(flagged),
            "flagged": [{"row_no": n, "text": tb.render_row(table, view.header_row, r)}
                        for n, r in flagged[:MAX_FLAGGED_KEPT]],
            # every flagged row's number (the texts above stop at MAX_FLAGGED_KEPT): the review screen's register
            # view marks them all, however long the table
            "flagged_rows": sorted(n for n, _ in flagged),
            "columns": {role: head[c] for role, c in cols.items() if c < len(head)},
            "suspicious": bool(set(table.get("suspicious_rows", [])) & {view.header_row + n for n, _ in flagged}),
            "notes": notes,
        })
    if not results:
        return None
    return {"strict": bool(rule.get("strict")), "explain": rule.get("explain", "rows that break the rule"),
            "rows_checked": sum(t["rows_checked"] for t in results),
            "flagged_count": sum(t["flagged_count"] for t in results), "tables": results}


def finding_text(finding: dict, max_rows: int = 25) -> str:
    """The finding as prompt lines: what was checked, how many rows, and the flagged rows verbatim."""
    lines = []
    shown = 0
    for t in finding["tables"]:
        columns = ", ".join(f"{role} = '{h}'" for role, h in t["columns"].items())
        lines.append(f"- {t['file_name']} ({t['location']}): {t['rows_checked']} rows checked "
                     f"(columns used: {columns}); {t['flagged_count']} flagged as {finding['explain']}."
                     + (f" Notes: {'; '.join(t['notes'])}." if t["notes"] else ""))
        for row in t["flagged"]:
            if shown == max_rows:
                break
            lines.append(f"    row {row['row_no']}: {row['text']}")
            shown += 1
    if finding["flagged_count"] > shown:
        lines.append(f"    ... and {finding['flagged_count'] - shown} more flagged rows")
    return "\n".join(lines)
