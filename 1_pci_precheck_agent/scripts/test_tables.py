r"""Tests the row-by-row table checks: components/tables.py (extraction, dates, ports), components/table_rules.py
(the rules in data/prechecks.yaml), and their place in the graph (verify_evidence). No LLM calls, no database:
the column mapping the LLM would make (agent/nodes.map_tables) is made here from the header names.

    .venv\Scripts\python scripts\test_tables.py           everything, including Docling on Excel/CSV and the samples
    .venv\Scripts\python scripts\test_tables.py --quick   skip the sample pictures and documents (OCR takes minutes)

Most cases are layouts the samples DON'T have (other column names, US dates, Excel serials, ports as names and
ranges, an OCR-shifted cell), so the rules are tested for client tables in general, not for one fictional company.
Today is fixed at 2026-12-09 so the date rules give the same answer every day. Exit code 1 if a check fails.
"""

import argparse
import csv
import re
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from components import table_rules as tr, tables as tb  # noqa: E402
from components.catalog import checks_for, document_types, load_catalog, table_roles  # noqa: E402

TODAY = date(2026, 12, 9)
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def rule(check_id: str) -> tuple[dict, dict]:
    """(table_rule, the type's table_roles) of a catalog check."""
    for t in document_types():
        for c in t["checks"]:
            if c["id"] == check_id:
                return c["table_rule"], t.get("table_roles", {})
    raise KeyError(check_id)


def table(rows: list[list[str]], file_name: str = "test.xlsx", table_id: str = "d1-t0") -> dict:
    return {"table_id": table_id, "file_name": file_name, "location": "sheet 'Sheet1'", "page": 1, "rows": rows}


def map_by_headers(t: dict, wanted: dict[str, str], doc_type: str) -> dict | None:
    """What the LLM's column mapping would give, from header names (regexes): the header row is the first of the
    top 10 rows where at least half of the wanted headers match. Then checked like the LLM's (check_mapping)."""
    for n, row in enumerate(t["rows"][:10]):
        cols = {role: next((i for i, cell in enumerate(row) if re.search(rx, cell, re.I)), None)
                for role, rx in wanted.items()}
        if sum(c is not None for c in cols.values()) * 2 >= len(wanted):
            return tr.check_mapping(t, n, cols, table_roles(doc_type))
    return None


def flagged(check_id: str, tables: list[dict], maps: dict) -> list[str]:
    """The labels (first cell) of the rows a check's rule flags."""
    r, roles = rule(check_id)
    found = tr.evaluate(r, tables, maps, roles, today=TODAY)
    if found is None:
        return ["<not checked>"]
    return [row["text"].split(",")[0] for t in found["tables"] for row in t["flagged"]]


# ---------- Parsers ----------

def parsers() -> None:
    print("Dates, ports and 'any'")
    cases = [("2026-03-04", True, date(2026, 3, 4)), ("2026-03-04 00:00:00", True, date(2026, 3, 4)),
             ("04/03/2026", True, date(2026, 3, 4)), ("04/03/2026", False, date(2026, 4, 3)),
             ("25/03/2026", False, date(2026, 3, 25)), ("12 Mar 2026", True, date(2026, 3, 12)),
             ("12-Mar-26", True, date(2026, 3, 12)), ("March 12, 2026", True, date(2026, 3, 12)),
             ("November 2024", True, date(2024, 11, 30)), ("46000", True, date(2025, 12, 9)),
             ("Fixed - retested 11 Aug 2026", True, date(2026, 8, 11)), ("n/a", True, None),
             ("Complete", True, None), ("12", True, None), ("31/02/2026", True, None)]
    bad = [(t, df, exp, got) for t, df, exp in cases if (got := tb.parse_date(t, df)) != exp]
    check(f"{len(cases)} date formats read (ISO, day/month-first, names, month-year, Excel serial, junk)",
          not bad, str(bad))
    check("a column with 25/03/2026 is day-first", tb.column_dayfirst(["01/02/2026", "25/03/2026"]) == (True, False))
    check("a column with 03/25/2026 is month-first", tb.column_dayfirst(["01/02/2026", "03/25/2026"]) == (False, False))
    check("a column that never tells is day-first, flagged ambiguous",
          tb.column_dayfirst(["01/02/2026", "03/04/2026"]) == (True, True))
    check("months back across a year and a short month", tb.add_months(date(2026, 3, 31), -13) == date(2025, 2, 28))

    targets = [21, 23, 80, "telnet", "ftp", "http", "snmpv2c", "snmp v2"]
    port_cases = [("TCP-23", ["23"]), ("tcp/23", ["23"]), ("23/tcp", ["23"]), ("TCP 21-25", ["21", "23"]),
                  ("Telnet", ["telnet"]), ("HTTPS", []), ("TCP-8443", []), ("TCP 443", []), ("http", ["http"]),
                  ("udp/161 snmpv2c", ["snmpv2c"]), ("SNMP v2", ["snmp v2"]), ("10.20.0.0/16", []),
                  ("10.80.1.23", []), ("TCP 80-443", ["80"]), ("any", [])]
    bad = [(t, exp, got) for t, exp in port_cases if (got := tb.port_hits(t, targets)) != exp]
    check(f"{len(port_cases)} service cells: ports, ranges, names; IP addresses and HTTPS don't count", not bad, str(bad))
    any_yes = ["any", "Any", "*", "0.0.0.0/0", "::/0", "tcp/any", "all", "any (all hosts)", "All services"]
    any_no = ["Internet", "anycast-gw", "CDE-NET", "company", "10.0.0.0/8", ""]
    check("'any' in its spellings, not in look-alikes",
          all(tb.is_any(v) for v in any_yes) and not any(tb.is_any(v) for v in any_no),
          str([v for v in any_yes if not tb.is_any(v)] + [v for v in any_no if tb.is_any(v)]))
    check("empty-looking cells", all(tb.is_empty(v) for v in ["", " ", "-", "N/A", "none", "TBC"])
          and not tb.is_empty("0") and not tb.is_empty("No"))


# ---------- Rules on layouts the samples don't have ----------

def training_rules() -> None:
    print("\nTraining register (SAT-01, SAT-03): US dates, other column names, a lapsed status, a new joiner")
    t = table([
        ["Training register - exported 12/01/2026", "", "", "", ""],
        ["Employee", "Hired", "Last refresher", "Policy sign-off", "State"],
        ["Ann Lee", "06/15/2019", "02/10/2026", "02/10/2026", "Current"],
        ["Bo Chan", "03/01/2018", "11/30/2024", "11/30/2025", "Current"],    # refresher over 12 months ago
        ["Cy Diaz", "10/01/2026", "", "", "Onboarding"],                     # new joiner: not yet due
        ["Di Ekko", "04/20/2020", "N/A", "01/05/2026", "Current"],           # no refresher, not new
        ["Ed Faro", "07/07/2021", "05/05/2026", "05/05/2026", "Lapsed"],     # status says so
    ])
    wanted = {"person": "employee", "hire_date": "hired", "annual_training_date": "refresher",
              "policy_ack_date": "sign-off", "status": "state"}
    m = map_by_headers(t, wanted, "security_awareness_training")
    check("header found below an export title (row 1)", bool(m) and m["header_row"] == 1, str(m))
    maps = {t["table_id"]: m}
    check("SAT-01 flags the old refresher, the missing one and the lapsed status, not the new joiner",
          flagged("SAT-01", [t], maps) == ["Bo Chan", "Di Ekko", "Ed Faro"], str(flagged("SAT-01", [t], maps)))
    check("SAT-03 flags a policy sign-off 12 months and 9 days old; the new joiner without one isn't flagged",
          flagged("SAT-03", [t], maps) == ["Bo Chan"], str(flagged("SAT-03", [t], maps)))
    t2 = table([["Name", "Joined", "Annual training"], ["X", "2019-01-01", "45000"], ["Y", "2019-01-01", "46100"],
                ["Z", "2019-01-01", "2026-11-02"]])
    m2 = map_by_headers(t2, {"person": "name", "hire_date": "joined", "annual_training_date": "annual"},
                        "security_awareness_training")
    check("Excel serial dates: 45000 (2023) is flagged, 46100 (2026) is not",
          flagged("SAT-01", [t2], {t2["table_id"]: m2}) == ["X"], str(flagged("SAT-01", [t2], {t2["table_id"]: m2})))
    t3 = table([["Name", "Status"], ["A", "Complete"], ["B", "Not started"], ["C", "Complete"]])
    m3 = map_by_headers(t3, {"person": "name", "status": "status"}, "security_awareness_training")
    check("a register with only a status column is still checked (needs_any)",
          flagged("SAT-01", [t3], {t3["table_id"]: m3}) == ["B"])
    t4 = table([["Name", "Team"], ["A", "IT"], ["B", "HR"]])
    m4 = map_by_headers(t4, {"person": "name"}, "security_awareness_training")
    check("a table with neither dates nor status is not checked (falls back to retrieval)",
          flagged("SAT-01", [t4], {t4["table_id"]: m4}) == ["<not checked>"])


def firewall_rules() -> None:
    print("\nFirewall export (FW-01/04/05): ports as names and ranges, 'any' spellings, deny rules ignored")
    t = table([
        ["Rule", "From", "To", "Port", "Verdict", "Remark"],
        ["r1", "0.0.0.0/0", "WEB-DMZ", "tcp/443", "permit", "public site"],
        ["r2", "CORP", "CDE-DB", "tcp/23", "permit", "legacy admin"],
        ["r3", "JUMP", "CDE-APP", "TCP 21-25", "accept", "-"],
        ["r4", "MON", "CDE-ALL", "udp/161 snmpv2c", "permit", ""],
        ["r5", "CDE-APP", "PSP", "HTTPS", "permit", "card auth"],
        ["r6", "any", "any", "telnet", "deny", ""],                        # a deny rule: none of this counts
        ["r7", "CDE-APP", "any", "TCP-8443", "Allow", "egress to PSP"],
    ], file_name="rules.csv")
    m = map_by_headers(t, {"rule_id": "rule", "source": "from", "destination": "to", "service": "port",
                           "action": "verdict", "comment": "remark"}, "firewall_ruleset")
    maps = {t["table_id"]: m}
    check("FW-01: allow rules with 'any' (0.0.0.0/0 source, any destination); the deny rule isn't one",
          flagged("FW-01", [t], maps) == ["r1", "r7"], str(flagged("FW-01", [t], maps)))
    check("FW-04: allow rules whose remark is empty or '-'", flagged("FW-04", [t], maps) == ["r3", "r4"],
          str(flagged("FW-04", [t], maps)))
    check("FW-05: tcp/23, a 21-25 range and snmpv2c; not HTTPS or 8443, not the denied telnet",
          flagged("FW-05", [t], maps) == ["r2", "r3", "r4"], str(flagged("FW-05", [t], maps)))
    # OCR put "allow" into the service column and "temp" into the action column (seen on fw_rules_weak.png)
    shifted = table([["Rule", "Source", "Destination", "Service", "Action", "Comment"],
                     ["20", "CORP", "CDE-NET", "TCP 23 (Telnet) allow", "temp", ""],
                     ["40", "LB", "PAY-GW", "TCP 443 allow", "", "card payments"],
                     ["90", "any", "any", "any", "drop", "cleanup"]])
    ms = map_by_headers(shifted, {"rule_id": "rule", "source": "source", "destination": "destination",
                                  "service": "service", "action": "action", "comment": "comment"}, "firewall_ruleset")
    check("an allow shifted into another column still counts as an allow rule (FW-05 flags the Telnet row)",
          flagged("FW-05", [shifted], {shifted["table_id"]: ms}) == ["20"],
          str(flagged("FW-05", [shifted], {shifted["table_id"]: ms})))


def new_type_rules() -> None:
    print("\nNew spreadsheet types: vulnerability scans, providers, inventory")
    scan = table([["Host", "Plugin", "Risk", "State", "Last seen"],
                  ["10.0.0.5", "OpenSSL", "Critical", "Fixed", "2026-11-20"],
                  ["10.0.0.6", "Apache", "High", "Active", "2026-11-20"],
                  ["10.0.0.7", "SMBv1", "4", "Open", "2026-11-19"],
                  ["10.0.0.8", "TLS 1.0", "9.8", "Not fixed", "2026-11-19"],
                  ["10.0.0.9", "Banner", "Medium", "Open", "2026-11-18"]])
    ms = map_by_headers(scan, {"host": "host", "vulnerability": "plugin", "severity": "risk", "status": "state",
                               "scan_date": "seen"}, "vulnerability_scan_report")
    maps = {scan["table_id"]: ms}
    check("VS-01: critical/high (by word, 1-5 level or CVSS) not fixed; the medium is ignored",
          flagged("VS-01", [scan], maps) == ["10.0.0.6", "10.0.0.7", "10.0.0.8"], str(flagged("VS-01", [scan], maps)))
    check("VS-02: newest scan 2026-11-20 is within 3 months", flagged("VS-02", [scan], maps) == [])
    old = table([["Host", "Severity", "Status", "Scan date"], ["a", "High", "Fixed", "01/06/2026"],
                 ["b", "Low", "Open", "02/06/2026"]])
    mo = map_by_headers(old, {"host": "host", "severity": "severity", "status": "status", "scan_date": "scan"},
                        "vulnerability_scan_report")
    check("VS-02: newest scan 2 June 2026 is more than 3 months old (the row with that date is shown)",
          flagged("VS-02", [old], {old["table_id"]: mo}) == ["b"], str(flagged("VS-02", [old], {old["table_id"]: mo})))

    tp = table([["Provider", "Service", "Contract", "AOC date", "Responsibilities"],
                ["PayCo", "Card processing", "Signed 2024", "2026-05-01", "Matrix v3"],
                ["HostCo", "Hosting", "Pending", "2025-02-01", "Matrix v2"],
                ["MailCo", "", "Yes", "", ""]])
    mt = map_by_headers(tp, {"provider": "provider", "service": "service", "agreement": "contract",
                             "aoc_date": "aoc", "responsibility": "responsib"}, "third_party_service_providers")
    maps = {tp["table_id"]: mt}
    got = {c: flagged(c, [tp], maps) for c in ("TPSP-01", "TPSP-02", "TPSP-03", "TPSP-04")}
    check("TPSP-01..04: no service, pending agreement, old or missing AOC, no responsibilities",
          got == {"TPSP-01": ["MailCo"], "TPSP-02": ["HostCo"], "TPSP-03": ["HostCo", "MailCo"],
                  "TPSP-04": ["MailCo"]}, str(got))

    inv = table([["Hostname", "Role", "OS", "Support", "End of support", "Upgrade plan"],
                 ["db01", "Card database", "RHEL 9", "Supported", "2032-05-31", ""],
                 ["web01", "", "Ubuntu 22.04", "Supported", "2027-04-30", ""],
                 ["app01", "Payment app", "Windows Server 2012 R2", "End of life", "2023-10-10", ""],
                 ["app02", "Batch", "Windows Server 2012 R2", "Extended", "2023-10-10", "CHG-88 migrate Q1"],
                 ["fw01", "Firewall", "OS 9", "Unsupported", "", ""]])
    mi = map_by_headers(inv, {"component": "hostname", "function": "role", "software": "os", "support_status": "support$",
                              "eol_date": "end of support", "plan": "plan"}, "asset_inventory")
    maps = {inv["table_id"]: mi}
    check("INV-01: a component with no function", flagged("INV-01", [inv], maps) == ["web01"])
    check("INV-02: end of life with no plan (by date or status); the one with a plan isn't flagged",
          flagged("INV-02", [inv], maps) == ["app01", "fw01"], str(flagged("INV-02", [inv], maps)))
    no_plan = {**mi, "columns": {k: v for k, v in mi["columns"].items() if k != "plan"}}
    check("INV-02 with no plan column at all: every end-of-life component is flagged (if_unmapped)",
          flagged("INV-02", [inv], {inv["table_id"]: no_plan}) == ["app01", "app02", "fw01"])


# ---------- Mapping check, page breaks, rendering, quotes ----------

def plumbing() -> None:
    print("\nMapping check, page breaks, rendering and the quote check")
    t = table([["Name", "Team", "Refresher"], ["A", "IT", "2026-01-01"], ["B", "HR", "2026-02-01"]])
    roles = table_roles("security_awareness_training")
    m = tr.check_mapping(t, 0, {"person": 0, "annual_training_date": 1, "status": 9, "bogus": 2}, roles)
    check("a date role on a text column, a column that doesn't exist and an unknown role are dropped",
          m["columns"] == {"person": 0} and set(m["dropped"]) == {"annual_training_date", "status"}, str(m))
    check("an impossible header row gives no mapping", tr.check_mapping(t, 7, {"person": 0}, roles) is None)
    pieces = [{"page": 1, "rows": [["ID", "Asset"], ["R1", "a"], ["R2", "b"]]},
              {"page": 2, "rows": [["R3", "c"], ["R4", "d"]]},
              {"page": 3, "rows": [["ID", "Asset"], ["R5", "e"]]},
              {"page": 5, "rows": [["x", "y"], ["1", "2"]]}]
    merged = tb._merge_page_breaks(pieces)
    check("a table running over pages 1-3 is joined (a repeated header dropped); page 5 stays separate",
          [len(p["rows"]) for p in merged] == [6, 2], str([p["rows"] for p in merged]))
    sat = table([["", "A", "B", "C"], ["", "1 Exported 30 Nov 2026", "", ""],
                 ["2", "Emp ID", "Name", "Status"], ["8", "W1080", "Farhan Qureshi", "Overdue"]])
    row = tb.render_row(sat, 2, sat["rows"][3])
    check("a row renders like the chunker's table text; the row-number column is left out",
          row == "W1080, Name = Farhan Qureshi. W1080, Status = Overdue", row)
    from agent.nodes import _normalise, _quote_found
    text = _normalise(tb.table_text(sat, 2))
    check("the quote check accepts a flagged row's cells, with or without the row label",
          _quote_found(_normalise("W1080, Status = Overdue"), text)
          and _quote_found(_normalise("Name = Farhan Qureshi. Status = Overdue"), text))
    check("...and refuses a cell that isn't there", not _quote_found(_normalise("W1080, Status = Complete"), text))
    capped = tb.cap_tables([table([["a", "b"]] * 400), table([["a", "b"]] * 400, table_id="d1-t1")], max_cells=1000)
    check("the review's cell cap keeps the first rows and says how many there were",
          [len(t["rows"]) for t in capped] == [400, 100] and capped[1]["truncated_from"] == 400)


def mapping_model() -> None:
    print("\nThe column mapping's own model (TABLE_MAP_MODEL)")
    import config
    from agent import nodes

    seen = {}

    def fake_ask(schema, prompt, attempts=6, model=None):
        seen["model"], seen["prompt"] = model, prompt
        return nodes.TableColumnMap(header_row=1, columns=[
            nodes.ColumnChoice(role="person", column=1), nodes.ColumnChoice(role="status", column=2)])

    real, nodes.ask_structured = nodes.ask_structured, fake_ask
    try:
        t = table([["Exported 30 Nov 2026", "", ""], ["Emp ID", "Name", "Status"],
                   ["W1043", "Aisha Rahman", "Complete"], ["W1080", "Farhan Qureshi", "Overdue"]])
        got = nodes.map_table(t, "security_awareness_training")
        check("map_table sends the call to TABLE_MAP_MODEL and keeps the checked mapping",
              seen["model"] == config.TABLE_MAP_MODEL and got and got["columns"] == {"person": 1, "status": 2},
              f"{seen['model']}, {got and got['columns']}")
        nodes.map_table(t, "security_awareness_training", model="openai/gpt-oss-20b")
        check("...or to the model it is given (the comparison script)", seen["model"] == "openai/gpt-oss-20b")
        check("the prompt shows the first rows with [column numbers], not the whole table",
              "[1] Farhan Qureshi" in seen["prompt"] and "4 rows in all" in seen["prompt"])

        def fake_classify(schema, prompt, attempts=6, model=None):
            seen["model"] = model
            return nodes.DocClassification(doc_type="security_awareness_training", confidence=0.9)
        nodes.ask_structured = fake_classify
        got = nodes._classify_file("Security awareness training completion report")
        check("classification goes to CLASSIFY_MODEL, and both default to GPT-OSS 20B (not 120B's daily budget)",
              seen["model"] == config.CLASSIFY_MODEL and got["doc_type"] == "security_awareness_training"
              and config.SMALL_LLM_MODEL == "openai/gpt-oss-20b",
              f"{seen['model']}, {got['doc_type']}")
    finally:
        nodes.ask_structured = real
    import groq
    import httpx
    from agent import llm

    calls = []

    def writes_prose_first():
        calls.append(1)
        if len(calls) == 1:  # the error Groq gave when GPT-OSS 20B wrote its reasoning instead of the tool call
            raise groq.BadRequestError(
                "Error code: 400 - {'error': {'message': 'Parsing failed.', 'code': 'output_parse_failed'}}",
                response=httpx.Response(400, request=httpx.Request("POST", "http://groq.test")), body=None)
        return "answer"
    check("an answer Groq can't parse (output_parse_failed) is asked for again, not given up",
          llm._with_retry(writes_prose_first) == "answer" and len(calls) == 2)
    shared, other = config.get_llm(), config.get_llm("openai/gpt-oss-20b")
    check("get_llm: LLM_MODEL is the shared client; another model gets its own, cached",
          shared is config.get_llm(config.LLM_MODEL) and other is not shared
          and other is config.get_llm("openai/gpt-oss-20b") and other.model_name == "openai/gpt-oss-20b")
    openrouter_route(config, llm)


def openrouter_route(config, llm) -> None:
    """LLM_PROVIDER=openrouter: the client OpenRouter gets, pinned to Groq, and its errors handled like Groq's.
    No call is made (the client is only built), so no key or network is needed."""
    import os

    import httpx
    import openai

    saved, key = config.LLM_PROVIDER, os.environ.get("OPENROUTER_API_KEY")
    os.environ.setdefault("OPENROUTER_API_KEY", "test-key-never-sent")
    try:
        config.LLM_PROVIDER = "openrouter"
        client = config._chat_model("openai/gpt-oss-120b")
        judge = config.get_llm(config.REPORT_JUDGE_MODEL, config.REPORT_JUDGE_PROVIDER)
        config.LLM_PROVIDER = "azure"
        try:
            config._chat_model("openai/gpt-oss-120b")
            unknown_refused = False
        except ValueError:
            unknown_refused = True
    finally:
        config.LLM_PROVIDER = saved
        if key is None:
            os.environ.pop("OPENROUTER_API_KEY", None)
    provider = (client.extra_body or {}).get("provider", {})
    check("LLM_PROVIDER=openrouter: OpenRouter's address, the same model id and settings, pinned to Groq with "
          "no fallback to another host; an unknown provider is refused",
          type(client).__name__ == "ChatOpenAI" and client.openai_api_base == config.OPENROUTER_BASE_URL
          and client.model_name == "openai/gpt-oss-120b" and client.temperature == config.TEMPERATURE
          and client.max_tokens == config.MAX_TOKENS and provider.get("order") == [config.OPENROUTER_PROVIDER]
          and config.OPENROUTER_PROVIDER == "groq" and provider.get("allow_fallbacks") is False
          and provider.get("require_parameters") is True and unknown_refused, str(provider))

    check("the report judge keeps its own route: Groq directly, even when LLM_PROVIDER=openrouter",
          type(judge).__name__ == "ChatGroq" and judge.model_name == config.REPORT_JUDGE_MODEL
          and config.REPORT_JUDGE_PROVIDER == "groq", type(judge).__name__)

    def error(cls, status: int, text: str):
        return cls(text, response=httpx.Response(status, request=httpx.Request("POST", "http://openrouter.test")),
                   body=None)
    calls = []

    def limited_once():
        calls.append(1)
        if len(calls) == 1:  # OpenRouter passes Groq's 429 text through
            raise error(openai.RateLimitError, 429, "Error code: 429 - Rate limit reached. Please try again in 0.01s")
        return "answer"
    check("through OpenRouter: a rate limit is waited out and a malformed tool call retried, like Groq's; a bad key "
          "is not retried",
          llm._with_retry(limited_once) == "answer" and len(calls) == 2
          and llm.retryable_model_error(error(openai.BadRequestError, 400, "Error code: 400 - tool_use_failed"))
          and llm.retryable_model_error(error(openai.RateLimitError, 429, "Rate limit"))
          and not llm.retryable_model_error(error(openai.AuthenticationError, 401, "No auth credentials found")))


def graph_rails() -> None:
    print("\nverify_evidence: a quote from a table row, and the strict table rail")
    from agent.nodes import verify_evidence

    t = table([["Exported 30 Nov 2026", "", ""], ["Emp ID", "Name", "Status"],
               ["W1043", "Aisha Rahman", "Complete"], ["W1080", "Farhan Qureshi", "Overdue"]])
    t["suspicious_rows"] = []
    finding = {"strict": True, "explain": "people overdue for training", "rows_checked": 2, "flagged_count": 1,
               "tables": []}

    def result(verdict: str, quote: str, table_check: dict | None) -> dict:
        r = {"precheck_id": "SAT-01", "verdict": verdict, "reason": "r", "evidence_quote": quote,
             "evidence_chunk_id": None, "retrieved": []}
        return {**r, "table_check": table_check} if table_check else r

    def run(*results) -> list[dict]:
        state = {"chunks": [], "tables": [t], "table_maps": {t["table_id"]: {"header_row": 1, "columns": {}}},
                 "prechecks": [{"id": "SAT-01"}, {"id": "SAT-02"}], "results": list(results)}
        return verify_evidence(state)["checked_results"]

    out = run(result("fail", "W1080, Status = Overdue", finding))[0]
    check("a fail quoting a flagged row is verified, located in the sheet",
          out["evidence_verified"] and out["location"] == "test.xlsx, sheet 'Sheet1'" and out["verdict"] == "fail",
          str(out.get("location")))
    out = run(result("pass", "W1043, Status = Complete", finding))[0]
    check("a pass on a strict check with flagged rows becomes insufficient",
          out["verdict"] == "insufficient" and "Code checked every row" in out["reason"], out["reason"])
    out = run(result("pass", "W1043, Status = Complete", {**finding, "strict": False}))[0]
    check("...but not when the rule isn't strict", out["verdict"] == "pass")
    out = run(result("pass", "W1043, Status = Complete", {**finding, "flagged_count": 0}))[0]
    check("...nor when no row was flagged", out["verdict"] == "pass")

    # A "none of them" pass: no single row can show it, so code's check of every row is the evidence
    clean = {**finding, "flagged_count": 0, "tables": [{"table_id": t["table_id"], "file_name": "test.xlsx",
                                                        "location": "sheet 'Sheet1'", "flagged": []}]}
    out = run(result("pass", "", clean))[0]
    check("a pass with no quote stands when code checked every row and flagged none",
          out["verdict"] == "pass" and out["evidence_verified"] and out["evidence_by_table"]
          and out["location"] == "test.xlsx, sheet 'Sheet1'", f"{out['verdict']}, {out.get('location')}")
    out = run(result("pass", "every provider has a signed contract", clean))[0]
    check("...a quote that isn't in the document is kept aside, not shown as evidence",
          out["verdict"] == "pass" and out["evidence_quote"] == ""
          and out["unverified_quote"] == "every provider has a signed contract")
    out = run(result("pass", "", finding))[0]
    check("...but not when rows were flagged (no quote: insufficient)", out["verdict"] == "insufficient"
          and not out["evidence_by_table"])
    out = run(result("pass", "", None))[0]
    check("...nor without a table check", out["verdict"] == "insufficient")
    out = run(result("pass", "", {**clean, "rows_checked": 0}))[0]
    check("...nor when no row was checked", out["verdict"] == "insufficient")
    t["suspicious_rows"] = [3]
    out = run(result("pass", "", clean))[0]
    check("...nor when the table has a row flagged as a possible injection", out["verdict"] == "insufficient"
          and "prompt injection" in out["reason"], out["reason"][:80])
    t["suspicious_rows"] = []
    out = run(result("fail", "", clean))[0]
    check("...and it never turns a fail into anything else", out["verdict"] == "fail"
          and not out["evidence_by_table"])

    # run_precheck's prompt: firm about flagged rows, and says when a pass may rest on the count
    import inspect

    from agent import nodes
    source = inspect.getsource(nodes.run_precheck)
    check("the precheck prompt says an unresolved flagged row means fail, and when a pass may rest on the count",
          "the verdict \"\n                   \"is fail" in source or "is fail, however many other rows comply" in source)


def front_matter() -> None:
    print("\nGEN-DATE sees each file's title block (the date above an export's table)")
    import inspect

    from agent import nodes

    def chunk(cid: str, file_name: str, page: int | None, text: str = "t") -> dict:
        return {"chunk_id": cid, "file_name": file_name, "page": page, "location": f"{file_name}, page {page}",
                "text": text}

    chunks = [chunk("d1-c001", "policy.docx", 1), chunk("d1-c000", "policy.docx", 1), chunk("d1-c002", "policy.docx", 2),
              chunk("d2-c000", "inv.xlsx", 1), chunk("d2-c001", "inv.xlsx", 1), chunk("d2-c002", "inv.xlsx", 2)]
    got = [c["chunk_id"] for c in nodes._front_chunks(chunks)]
    check("one first chunk per Word file, one per sheet of a spreadsheet, in document order",
          got == ["d1-c000", "d2-c000", "d2-c002"], str(got))
    many = [chunk(f"d{n}-c000", f"f{n}.pdf", 1) for n in range(1, 8)]
    check(f"at most {nodes.MAX_FRONT_CHUNKS} front chunks", len(nodes._front_chunks(many)) == nodes.MAX_FRONT_CHUNKS)
    hits = [{**chunks[3], "rank": 1}, {**chunks[2], "rank": 2}]
    out = nodes._with_front_chunks(hits, nodes._front_chunks(chunks))
    check("only the front chunks the search missed are added, marked and ranked after the hits",
          [(h["chunk_id"], h["rank"], bool(h.get("added_as_front"))) for h in out]
          == [("d2-c000", 1, False), ("d1-c002", 2, False), ("d1-c000", 3, True), ("d2-c002", 4, True)], str(out))
    check("no front chunks: the hits unchanged", nodes._with_front_chunks(hits, []) == hits)

    state = {"prechecks": [{"id": "GEN-DATE", "front_matter": True}, {"id": "GEN-APPROVAL"}], "chunks": chunks,
             "thread_id": "t", "classification": {}, "corrections": {}}
    sends = {s.arg["precheck"]["id"]: s.arg for s in nodes.dispatch_checks(state)}
    check("dispatch_checks gives front chunks only to a check marked front_matter",
          len(sends["GEN-DATE"]["front_chunks"]) == 3 and sends["GEN-APPROVAL"]["front_chunks"] == [])
    common = {c["id"]: c for c in load_catalog()["common_checks"]}
    check("the catalog marks GEN-DATE (only) as front_matter",
          common["GEN-DATE"].get("front_matter") is True
          and not any(c.get("front_matter") for i, c in common.items() if i != "GEN-DATE"))
    check("run_precheck adds them to the search's hits",
          "_with_front_chunks(hits" in inspect.getsource(nodes.run_precheck))
    # 2026-12-11: "copy ONE sentence" fixed IRP-01's merged quote but the model read it as a pass rule ("no
    # single sentence states both") and ISP-01 on bluepeak_policy_package went pass -> insufficient
    repair = re.sub(r'"\s*\n\s*"', "", inspect.getsource(nodes.run_precheck))  # the prompt's lines joined
    check("the repair call asks for whole sentences copied exactly, two places joined with '...', and says it's "
          "about quoting, not about what passes",
          "never merged, shortened or reworded" in repair and 'join them with \\"...\\"' in repair
          and "not about what passes" in repair and "copy ONE sentence" not in repair)

    # The two real misses: the date line is in the sheet's first chunk, which the search never returned
    from components.chunker import chunk_document
    from components.document_loader import convert
    from config import SAMPLES_DIR
    for path, date_text in [(SAMPLES_DIR / "independent" / "system_component_inventory.xlsx", "Exported 07 Dec 2026"),
                            (SAMPLES_DIR / "hard" / "vuln_rescan.xlsx", "completed 12 Jun 2026")]:
        file_chunks = [{**c, "file_name": path.name, "chunk_id": f"d1-{c['chunk_id']}"}
                       for c in chunk_document(convert(path))]
        front = nodes._front_chunks(file_chunks)
        check(f"{path.name}: a front chunk holds '{date_text}'", any(date_text in c["text"] for c in front),
              str([c["chunk_id"] for c in front]))


def fw03_criterion() -> None:
    print("\nFW-03 asks for a final deny of everything INTO the CDE (1.3.1), not of every destination")
    fw03 = next(c for t in load_catalog()["document_types"] for c in t.get("checks", []) if c["id"] == "FW-03")
    check("FW-03's pass criterion: any source and any service to the CDE",
          "into the CDE" in fw03["pass_criteria"] and "any destination also passes" in fw03["pass_criteria"],
          fw03["pass_criteria"])


# ---------- Catalog ----------

def catalog() -> None:
    print("\nCatalog: table roles and rules")
    load_catalog()
    check("every table_rule in data/prechecks.yaml is valid (checked when the catalog loads)", True)
    ids = {t["id"] for t in document_types()}
    check("the three spreadsheet types exist",
          {"asset_inventory", "vulnerability_scan_report", "third_party_service_providers"} <= ids)
    check("they run their own checks + GEN-DATE only",
          [c["id"] for c in checks_for("vulnerability_scan_report")] == ["VS-01", "VS-02", "GEN-DATE"])
    roles = table_roles("firewall_ruleset")
    bad_rules = [({"flag_when": {"role": "comment", "is_blank": True}}, "unknown operator"),
                 ({"flag_when": {"role": "colour", "is_empty": True}}, "unknown role"),
                 ({"flag_when": {"role": "comment", "older_than_months": 3}}, "a date operator on a text role"),
                 ({"flag_when": {"row_matches": "("}}, "a broken regex"),
                 ({"strict": True}, "no flag_when or latest"),
                 ({"flag_when": {"role": "comment", "is_empty": True}, "severity": 1}, "an unknown key")]
    for bad, why in bad_rules:
        try:
            tr.validate_rule(bad, roles, "TEST")
            check(f"a rule with {why} is refused", False)
        except (ValueError, re.error):
            check(f"a rule with {why} is refused", True)


# ---------- Files: Excel and CSV through Docling, and the sample pictures ----------

def spreadsheets() -> None:
    print("\nExcel and CSV through Docling (the same path as a PDF table)")
    from openpyxl import Workbook

    from components.document_loader import SUPPORTED, convert, sheet_names

    check(".xlsx and .csv are accepted", {".xlsx", ".csv"} <= SUPPORTED)
    for bad in ("old.xls", "book.ods"):
        try:
            convert(ROOT / bad)
            check(f"{bad} is refused", False)
        except ValueError as exc:
            check(f"{bad} is refused with a re-save hint", ".xlsx or .csv" in str(exc), str(exc))
    api = (ROOT / "api" / "main.py").read_text(encoding="utf-8")
    app = (ROOT / "app.py").read_text(encoding="utf-8")
    check("the API and the uploader allow the same file types as the loader",
          all(f'"{s}"' in api for s in SUPPORTED) and all(f'"{s[1:]}"' in app for s in SUPPORTED))

    with tempfile.TemporaryDirectory() as tmp:
        xlsx, csv_path = Path(tmp) / "register.xlsx", Path(tmp) / "rules.csv"
        wb = Workbook()
        ws = wb.active
        ws.title = "Register"
        ws.append(["Exported 30 Nov 2026"])
        ws.append([])
        ws.append(["Emp ID", "Name", "Start date", "Refresher completed", "Status"])
        ws.append(["W1", "A Person", date(2020, 1, 6), date(2026, 3, 4), "Complete"])
        ws.append(["W2", "B Person", date(2019, 5, 1), None, "Overdue"])
        ws.append(["W3", "C Person", date(2018, 2, 2), date(2025, 1, 2), "Complete"])
        ws.append(["W4", "D Person", date(2026, 10, 5), None, "Complete"])
        wb.create_sheet("Notes").append(["Notes"])
        wb.save(xlsx)
        with open(csv_path, "w", newline="", encoding="utf-8-sig") as f:  # a BOM and ";" like a European export
            w = csv.writer(f, delimiter=";")
            w.writerow(["No", "Source", "Destination", "Service", "Action", "Comment"])
            w.writerow(["1", "any", "PAY-APP", "tcp/23", "permit", ""])
            w.writerow(["2", "10.0.0.1", "DB", "443", "permit", "db access"])
            w.writerow(["3", "any", "any", "any", "deny", "cleanup"])

        tables = tb.extract_tables(convert(xlsx), "register.xlsx", sheet_names(xlsx), prefix="d1-t")
        check("Excel: the register is one table, named by its sheet (the export title is its own 1-cell table, "
              "too small to keep)", [(t["location"], len(t["rows"])) for t in tables] == [("sheet 'Register'", 5)],
              str([(t["location"], len(t["rows"])) for t in tables]))
        t = tables[0]
        m = map_by_headers(t, {"person": "name", "hire_date": "start", "annual_training_date": "refresher",
                               "status": "status"}, "security_awareness_training")
        check("Excel: date cells arrive as dates the rules can read",
              m and "annual_training_date" in m["columns"], str(m))
        check("Excel: SAT-01 flags W2 (overdue) and W3 (2025 refresher), not the new joiner W4",
              flagged("SAT-01", [t], {t["table_id"]: m}) == ["W2", "W3"], str(flagged("SAT-01", [t], {t["table_id"]: m})))

        tables = tb.extract_tables(convert(csv_path), "rules.csv", None, prefix="d2-t")
        check("CSV (';' and a BOM): one table, header first", len(tables) == 1 and tables[0]["rows"][0][0] == "No",
              str(tables[0]["rows"][0] if tables else None))
        t = tables[0]
        m = map_by_headers(t, {"rule_id": "^no$", "source": "source", "destination": "destination",
                               "service": "service", "action": "action", "comment": "comment"}, "firewall_ruleset")
        got = {c: flagged(c, [t], {t["table_id"]: m}) for c in ("FW-01", "FW-04", "FW-05")}
        check("CSV: rule 1 (any source, Telnet, no comment) flagged by FW-01/04/05; the deny rule by none",
              got == {"FW-01": ["1"], "FW-04": ["1"], "FW-05": ["1"]}, str(got))

        # 2026-12-12: Docling's CSV reader makes the FIRST line the header, so an export's title lines named every
        # column ("FW-011, 06 Dec 2026 = DENY. FW-011,  = Any") and FW-03's right quote couldn't be placed
        from agent import nodes
        from components.chunker import chunk_document
        titled = Path(tmp) / "titled.csv"
        titled.write_text("Exported on;06 Dec 2026\nDevice;EDGE-01\n\nNo;Source;Destination;Service;Action\n"
                          "1;any;PAY-APP;tcp/23;permit\n2;any;any;any;deny\n", encoding="utf-8")
        doc = convert(titled)
        tables = tb.extract_tables(doc, "titled.csv", None, prefix="d3-t")
        check("CSV with title lines: the table starts at its real header",
              len(tables) == 1 and tables[0]["rows"][0] == ["No", "Source", "Destination", "Service", "Action"],
              str(tables[0]["rows"][0] if tables else None))
        file_chunks = [{**c, "file_name": "titled.csv", "chunk_id": f"d3-{c['chunk_id']}"} for c in chunk_document(doc)]
        text = " ".join(c["text"] for c in file_chunks)
        check("CSV with title lines: cells are named by the real columns ('2, Action = deny')",
              "2, Action = deny" in text and "06 Dec 2026 =" not in text, "" if "2, Action = deny" in text else text[:200])
        front = nodes._front_chunks(file_chunks)[0]["text"]
        check("CSV with title lines: the title lines are text in the file's first chunk (GEN-DATE's front chunk)",
              "Exported on: 06 Dec 2026" in front, "" if "Exported on: 06 Dec 2026" in front else front[:80])

    from config import SAMPLES_DIR
    export = SAMPLES_DIR / "independent" / "cde_firewall_ruleset_export.csv"
    file_chunks = chunk_document(convert(export))
    text = " ".join(c["text"] for c in file_chunks)
    check(f"{export.name}: the catch-all rule reads 'FW-011, Action = DENY'", "FW-011, Action = DENY" in text)
    check(f"{export.name}: a table cut into {len(file_chunks) - 1} chunks has no '| - |' window header left (it sat "
          "inside the cut row after the repeated tail)", not any("| - |" in c["text"] for c in file_chunks))


# Header regexes per type, standing in for the LLM's mapping on the sample files
SAMPLE_HEADERS = {
    "security_awareness_training": {"person": "name$", "hire_date": "start|joined",
                                    "annual_training_date": "refresher|training completed",
                                    "policy_ack_date": "acknowledg|policy read", "status": "^status$"},
    "firewall_ruleset": {"rule_id": "^(no|rule|seq)$", "source": "^source$", "destination": "^destination$",
                         "service": "^service$", "action": "^action$", "comment": "^(comment|description)$"},
    "penetration_test_report": {"finding": "^(key|id|ref)$", "severity": "severity|^rating$",
                                "status": "^status$|remediation status", "resolution": "resolution|^retest$"},
    "asset_inventory": {"component": "hostname", "function": "^function$", "owner": "^owner$", "software": "^os",
                        "support_status": "vendor support", "eol_date": "end of support", "plan": "plan"},
    "vulnerability_scan_report": {"host": "^(host|ip)$", "vulnerability": "^(name|title)$",
                                  "severity": "^(risk|severity)$", "status": "state|^status$",
                                  "scan_date": "last seen|last detected"},
    "third_party_service_providers": {"provider": "^provider$", "service": "service provided",
                                      "agreement": "contract", "aoc_date": "aoc date",
                                      "compliance_status": "compliance status", "responsibility": "responsib"},
}
# (file, doc type, check, rows that must be flagged, by their first cell; a number = how many). A pass in the
# answer key must have none flagged by a strict rule, or the table rail would turn the right pass into
# "insufficient"; a fail should flag exactly the rows the answer key's note names.
SAMPLE_CASES = [
    ("hard/sat_lms_export.png", "security_awareness_training", "SAT-01", ["W1080", "W1183"]),
    ("hard/sat_lms_export.png", "security_awareness_training", "SAT-03", []),
    ("hard/fw_monitor_photo.jpg", "firewall_ruleset", "FW-04", ["5"]),   # rule 5, PayApp-Backup
    ("hard/fw_monitor_photo.jpg", "firewall_ruleset", "FW-05", []),
    ("hard/pentest_findings_tracker.png", "penetration_test_report", "PT-04", ["SEC-317"]),
    ("fw_rules_good.png", "firewall_ruleset", "FW-04", []),
    ("fw_rules_good.png", "firewall_ruleset", "FW-05", []),
    ("sat_records.docx", "security_awareness_training", "SAT-01", []),
    ("sat_records.docx", "security_awareness_training", "SAT-03", []),
    # The spreadsheets (hard set)
    ("hard/sat_register.xlsx", "security_awareness_training", "SAT-01", ["W1101", "W1170"]),
    ("hard/sat_register.xlsx", "security_awareness_training", "SAT-03", []),
    ("hard/fw_rules_export.csv", "firewall_ruleset", "FW-01", ["33"]),
    ("hard/fw_rules_export.csv", "firewall_ruleset", "FW-04", ["10", "22"]),
    ("hard/fw_rules_export.csv", "firewall_ruleset", "FW-05", ["6"]),
    ("hard/pentest_findings.xlsx", "penetration_test_report", "PT-04", ["NA-H-02"]),
    ("hard/asset_inventory.xlsx", "asset_inventory", "INV-01", ["WH-1004"]),
    ("hard/asset_inventory.xlsx", "asset_inventory", "INV-02", ["WH-1008"]),
    ("hard/asset_inventory_clean.csv", "asset_inventory", "INV-01", []),
    ("hard/asset_inventory_clean.csv", "asset_inventory", "INV-02", []),
    ("hard/vuln_scan_q4.csv", "vulnerability_scan_report", "VS-01", ["134862"]),
    ("hard/vuln_scan_q4.csv", "vulnerability_scan_report", "VS-02", []),
    ("hard/vuln_rescan.xlsx", "vulnerability_scan_report", "VS-01", []),
    ("hard/vuln_rescan.xlsx", "vulnerability_scan_report", "VS-02", 1),
    ("hard/tpsp_register.xlsx", "third_party_service_providers", "TPSP-01", []),
    ("hard/tpsp_register.xlsx", "third_party_service_providers", "TPSP-02", ["Skyline Hosting"]),
    ("hard/tpsp_register.xlsx", "third_party_service_providers", "TPSP-03", ["Northgate Call Recording"]),
    ("hard/tpsp_register.xlsx", "third_party_service_providers", "TPSP-04", []),
    ("hard/tpsp_register_clean.csv", "third_party_service_providers", "TPSP-02", []),
    ("hard/tpsp_register_clean.csv", "third_party_service_providers", "TPSP-03", []),
]
SPREADSHEETS_ONLY = [c for c in SAMPLE_CASES if c[0].endswith((".xlsx", ".csv"))]


def samples(cases: list) -> None:
    print("\nThe sample files (Docling, OCR for pictures; the mapping from header names)")
    from components.document_loader import convert, sheet_names
    from config import SAMPLES_DIR

    cache = {}
    for name, doc_type, check_id, expected in cases:
        path = SAMPLES_DIR / name
        if not path.exists():
            check(f"{name} exists (run the sample generators)", False)
            continue
        if name not in cache:
            cache[name] = tb.extract_tables(convert(path), path.name, sheet_names(path))
        tables = cache[name]
        maps = {t["table_id"]: m for t in tables if (m := map_by_headers(t, SAMPLE_HEADERS[doc_type], doc_type))}
        got = flagged(check_id, tables, maps)
        if isinstance(expected, int):
            check(f"{name} {check_id}: flags {expected} row", len(got) == expected and "<not checked>" not in got,
                  str(got))
        else:
            check(f"{name} {check_id}: flags {expected or 'nothing'}", got == expected, str(got))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--quick", action="store_true", help="skip the sample pictures and documents (OCR); the "
                                                                 "sample spreadsheets are still read")
    args = parser.parse_args()
    parsers()
    training_rules()
    firewall_rules()
    new_type_rules()
    plumbing()
    mapping_model()
    graph_rails()
    front_matter()
    fw03_criterion()
    catalog()
    spreadsheets()
    samples(SPREADSHEETS_ONLY if args.quick else SAMPLE_CASES)
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
