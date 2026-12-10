"""Tables in the evidence, read row by row: the same path for every format.

Why: some checks need EVERY row of a table. "Has everyone done the annual refresher?" is answered by two
"Overdue" rows in a 30-row training register; "does every allow rule have a comment?" by one empty cell in a
ruleset. Retrieval returns the 3 best chunks, so it can never prove that no row was missed, and a missed row
becomes a wrong pass. Here the rows are checked by code instead (components/table_rules.py).

One path for every format: Docling turns a PDF table, a Word table, an OCR'd screenshot or photo, an Excel sheet
and a CSV file into the same TableItem grid (cells as text). extract_tables() takes those grids from the
DoclingDocument before it is thrown away (agent/nodes.load_document), so nothing here depends on the format.

What client tables look like, and what is handled here:
    - the header isn't always the first row: an export title or a spreadsheet's column letters come first
      (the column mapping in agent/nodes.map_tables says which row it is);
    - a PDF table runs over several pages: the pieces are joined (_merge_page_breaks);
    - dates come in every format (ISO, 03/04/2026 day-first or month-first, 12 Mar 2026, Excel serials);
    - ports and services: TCP-23, tcp/23, 21-25, "telnet", next to IP addresses that must not count as ports;
    - "any" spelled many ways (any, *, all, 0.0.0.0/0).

Plain Python, no pandas: the rows stay plain lists, so they can live in the graph state (checkpointed as JSON).
"""

import calendar
import re
from datetime import date, datetime, timedelta

MIN_ROWS = 3  # a table needs a header and at least two rows to be worth a row-by-row check
MAX_CELLS = 20_000  # per review: what is kept for the row checks (a cap on the checkpoint's size)

# Cell values that mean "nothing here"
EMPTY_VALUES = {"", "-", "--", "---", "–", "—", "n/a", "na", "n.a.", "none", "null", "nil", "not applicable",
                "blank", "(blank)", "tbc", "tbd", "?"}


# ---------- Extraction (from a DoclingDocument) ----------

def extract_tables(doc, file_name: str, sheet_names: list[str] | None = None, prefix: str = "t") -> list[dict]:
    """Every table of a document as plain rows: [{"table_id", "file_name", "location", "page", "rows"}, ...].

    sheet_names: an Excel file's sheet names in order (Docling turns sheet N into page N), so the location
    reads "sheet 'Register'" instead of "page 1". Empty rows are dropped; tables smaller than MIN_ROWS x 2 skipped."""
    pieces = []
    for item in doc.tables:
        rows = [[_clean(cell.text) for cell in row] for row in item.data.grid]
        rows = [r for r in rows if any(r)]
        page = item.prov[0].page_no if item.prov else None
        pieces.append({"page": page, "rows": rows})
    tables = []
    for piece in _merge_page_breaks(pieces):
        rows = piece["rows"]
        if len(rows) < MIN_ROWS or max(len(r) for r in rows) < 2:
            continue
        page = piece["page"]
        if sheet_names and page and page <= len(sheet_names):
            location = f"sheet '{sheet_names[page - 1]}'"
        else:
            location = f"page {page}" if page else "table"
        tables.append({"table_id": f"{prefix}{len(tables)}", "file_name": file_name, "location": location,
                       "page": page, "rows": rows})
    return tables


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _merge_page_breaks(pieces: list[dict]) -> list[dict]:
    """A table that runs onto the next page arrives as two tables. What happened: risk_register.pdf has R1-R4 on
    page 1 and R5-R6 on page 2, and Docling even marks "R5 ..." as the second piece's header. A piece on the next
    page with the same number of columns is joined to the one before; if it repeats the header, the repeat goes."""
    merged = []
    for p in pieces:
        last = merged[-1] if merged else None
        if (last and p["rows"] and last["rows"] and p["page"] and last["last_page"]
                and p["page"] == last["last_page"] + 1 and len(p["rows"][0]) == len(last["rows"][0])):
            rows = p["rows"][1:] if p["rows"][0] == last["rows"][0] else p["rows"]
            last["rows"] = last["rows"] + rows
            last["last_page"] = p["page"]
            continue
        merged.append({**p, "last_page": p["page"]})
    return [{"page": m["page"], "rows": m["rows"]} for m in merged]


def cap_tables(tables: list[dict], max_cells: int = MAX_CELLS) -> list[dict]:
    """Keeps the review's tables under max_cells cells in total; a table cut short says so (`truncated_from`)."""
    kept, used = [], 0
    for t in tables:
        width = max(len(r) for r in t["rows"])
        room = (max_cells - used) // max(width, 1)
        if room < MIN_ROWS:
            break
        if len(t["rows"]) > room:
            t = {**t, "rows": t["rows"][:room], "truncated_from": len(t["rows"])}
        kept.append(t)
        used += len(t["rows"]) * width
    return kept


# ---------- Header and rows ----------

def is_empty(value: str | None) -> bool:
    return value is None or value.strip().lower() in EMPTY_VALUES


def _junk_header(text: str) -> bool:
    """A column header that names nothing: blank or a number (a screenshot's row-number column). Short headers
    like "ID" or "L" are real; a screenshot's column letters (A, B, C) are a row above the header, never in it."""
    return not text or text.isdigit()


def headers(table: dict, header_row: int) -> list[str]:
    row = table["rows"][header_row]
    width = max(len(r) for r in table["rows"])
    return row + [""] * (width - len(row))


def data_rows(table: dict, header_row: int) -> list[tuple[int, list[str]]]:
    """(row number in the table, cells) for every row below the header; repeats of the header (a table that runs
    over pages often repeats it) are skipped. Row numbers count from 1 at the first data row."""
    header = table["rows"][header_row]
    out = []
    for n, row in enumerate(table["rows"][header_row + 1:], start=1):
        if row == header or not any(row):
            continue
        out.append((n, row))
    return out


def render_row(table: dict, header_row: int, cells: list[str]) -> str:
    """A row as text, in the form the chunker gives table cells ("<row label>, <column> = <value>", cells joined
    by ". "), so the quote check (agent/nodes._quote_found) reads a quote from it like one from a chunk.
    The row label is the row's first cell under a real column header; columns with no real header (row numbers,
    column letters) are left out, and so are empty cells."""
    head = headers(table, header_row)
    real = [i for i, h in enumerate(head) if not _junk_header(h) and i < len(cells)]
    label_col = next((i for i in real if not is_empty(cells[i])), None)
    if label_col is None:
        return ""
    label = cells[label_col]
    return ". ".join(f"{label}, {head[i]} = {cells[i]}" for i in real if i != label_col and not is_empty(cells[i]))


def table_text(table: dict, header_row: int) -> str:
    """The whole table rendered row by row (render_row), for the quote check."""
    return ". ".join(t for _, cells in data_rows(table, header_row) if (t := render_row(table, header_row, cells)))


def preview(table: dict, max_rows: int = 8, max_cell: int = 40) -> str:
    """The first rows with row and column numbers, for the column-mapping prompt."""
    lines = []
    for n, row in enumerate(table["rows"][:max_rows]):
        lines.append(f"row {n}: " + " | ".join(f"[{i}] {c[:max_cell]}" for i, c in enumerate(row)))
    return "\n".join(lines)


# ---------- Dates ----------

_MONTHS = {name.lower(): i for i, name in enumerate(calendar.month_name) if name}
_MONTHS |= {name.lower(): i for i, name in enumerate(calendar.month_abbr) if name}
_MONTHS["sept"] = 9
_MONTH_RX = "|".join(sorted(_MONTHS, key=len, reverse=True))

_ISO = re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_NUMERIC = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})\b")
_DAY_MONTH_YEAR = re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s-]+({_MONTH_RX})\.?,?[\s-]+(\d{{4}}|\d{{2}})\b", re.I)
_MONTH_DAY_YEAR = re.compile(rf"\b({_MONTH_RX})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(\d{{4}})\b", re.I)
_MONTH_YEAR = re.compile(rf"\b({_MONTH_RX})\.?[\s-]+(\d{{4}})\b", re.I)
_SERIAL = re.compile(r"\d{5}(?:\.\d+)?")


def _year(text: str) -> int:
    y = int(text)
    return y + 2000 if y < 100 else y


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def parse_date(text: str | None, dayfirst: bool = True) -> date | None:
    """The first date in a cell, or None. Month-only dates ("November 2024") count as the month's LAST day: a
    check asking "within 12 months?" then gives the document the benefit of the doubt."""
    if is_empty(text):
        return None
    text = text.strip()
    if m := _ISO.search(text):
        return _safe(int(m[1]), int(m[2]), int(m[3]))
    if m := _DAY_MONTH_YEAR.search(text):
        return _safe(_year(m[3]), _MONTHS[m[2].lower()], int(m[1]))
    if m := _MONTH_DAY_YEAR.search(text):
        return _safe(int(m[3]), _MONTHS[m[1].lower()], int(m[2]))
    if m := _NUMERIC.search(text):
        a, b, y = int(m[1]), int(m[2]), _year(m[3])
        day, month = (a, b) if dayfirst else (b, a)
        return _safe(y, month, day) or _safe(y, day, month)  # 25/03 read month-first still means 25 March
    if m := _MONTH_YEAR.search(text):
        y, mo = int(m[2]), _MONTHS[m[1].lower()]
        return date(y, mo, calendar.monthrange(y, mo)[1])
    if _SERIAL.fullmatch(text) and 20_000 <= float(text) <= 80_000:  # an Excel date stored as a number
        return date(1899, 12, 30) + timedelta(days=int(float(text)))
    return None


def column_dayfirst(values: list[str]) -> tuple[bool, bool]:
    """(dayfirst, ambiguous) for a column of dates like 03/04/2026. A first number above 12 means day-first, a
    second number above 12 month-first. If no value tells, day-first is assumed (ambiguous=True)."""
    pairs = [(int(m[1]), int(m[2])) for v in values if v and not _ISO.search(v) and (m := _NUMERIC.search(v))]
    if any(a > 12 for a, _ in pairs):
        return True, False
    if any(b > 12 for _, b in pairs):
        return False, False
    return True, bool(pairs)


def add_months(d: date, months: int) -> date:
    """d moved by a number of months (negative: back), the day clamped to the month's length."""
    total = d.year * 12 + d.month - 1 + months
    y, m = divmod(total, 12)
    return date(y, m + 1, min(d.day, calendar.monthrange(y, m + 1)[1]))


def today() -> date:
    return datetime.now().date()


# ---------- Ports, services and "any" ----------

_IP = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}(?:/\d{1,2})?\b")
_PORT = re.compile(r"(?<![\w.])(\d{1,5})(?:\s*-\s*(\d{1,5}))?(?![\d.])")


def ports(text: str) -> list[tuple[int, int]]:
    """The port numbers and ranges in a service cell, as (low, high): "TCP-23" -> [(23, 23)], "tcp/21-25" ->
    [(21, 25)]. IP addresses and CIDR masks are removed first, so 10.20.0.0/16 gives no port 16 or 20."""
    found = []
    for m in _PORT.finditer(_IP.sub(" ", text or "")):
        low = int(m[1])
        high = int(m[2]) if m[2] else low
        if 0 < low <= 65535 and low <= high <= 65535:
            found.append((low, high))
    return found


def port_hits(text: str, targets: list) -> list[str]:
    """Which of the targets a service cell allows: numbers (inside a port or range) and names (whole words,
    case-insensitive: "telnet", "snmpv2c"). "https" does not count as "http"."""
    hits = []
    spans = ports(text)
    for t in targets:
        if isinstance(t, int):
            if any(low <= t <= high for low, high in spans):
                hits.append(str(t))
        elif re.search(rf"(?<![\w-]){re.escape(str(t))}(?![\w-])", text or "", re.I):
            hits.append(str(t))
    return hits


_ANY = re.compile(r"(?:(?:tcp|udp|ip|ipv4|ipv6)[ /-]?)?(?:any|any4|any6|all|\*|0\.0\.0\.0/0|::/0|all traffic|"
                  r"all ports|all services|any service|any ipv4)(?: \(.*\))?", re.I)


def is_any(text: str | None) -> bool:
    """"any" in its usual spellings: any, *, all, 0.0.0.0/0, ::/0, "tcp/any", "any (all hosts)"."""
    return bool(text) and _ANY.fullmatch(text.strip()) is not None
