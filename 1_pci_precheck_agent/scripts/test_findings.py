r"""Tests what each check asks and the value found (the review screen's tables), and the register view of the
package's tables. No LLM, no database:
    .venv\Scripts\python scripts\test_findings.py

What it checks:
    - every check in the catalog lists 1-3 distinct `asks`, and a bad list fails when the catalog loads
    - load_prechecks gives each check its heading (the common checks under one, the type's own under its name)
    - agent/nodes._check_found: one entry per ask in the catalog's order; an unknown ask dropped, a missing one
      "Not stated"; a value whose numbers and names are in its passage verified ("Oct" for October too); one whose
      facts are in another passage verified there; an invented name or number unverified; a value with nothing to
      check (just "Annually") unchecked; counts made by the table check ("3 of 40") accepted
    - ui.components.findings_table: every cell escaped, a check's cells span its asks, the marks for "Not stated"
      and an unverified value, and the fallback row for a review from before the asks existed
    - ui.components.register_rows / register_flags: the mapped columns titled by role, every flagged row marked
      (flagged_rows, or the older flagged list), a repeated header row skipped, "All columns" adds the rest
"""

import copy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent import nodes  # noqa: E402
from components import catalog  # noqa: E402
from ui import components as ui  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def raises(fn) -> bool:
    try:
        fn()
    except ValueError:
        return True
    return False


# ---------- The catalog ----------
cat = catalog.load_catalog()
checks = cat["common_checks"] + [c for t in cat["document_types"] for c in t["checks"]]
check("every check lists 1-3 distinct asks", all(1 <= len(c["asks"]) <= 3 for c in checks), f"{len(checks)} checks")
bad = copy.deepcopy(cat)
del bad["common_checks"][0]["asks"]
check("a check without asks fails when the catalog loads", raises(lambda: catalog._validate_asks(bad)))
bad = copy.deepcopy(cat)
bad["common_checks"][1]["asks"] = ["Approver", "approver"]
check("repeated asks fail", raises(lambda: catalog._validate_asks(bad)))
bad = copy.deepcopy(cat)
bad["common_checks"][1]["asks"] = ["a", "b", "c", "d"]
check("more than 3 asks fail", raises(lambda: catalog._validate_asks(bad)))

groups = {c["id"]: c["group"] for c in nodes.load_prechecks({"doc_type": "asset_inventory"})["prechecks"]}
check("each check gets its heading", groups == {"INV-01": "12.5 System Component Inventory",
                                                 "INV-02": "12.5 System Component Inventory",
                                                 "GEN-DATE": ui.GENERAL_GROUP}, str(groups))

# ---------- _check_found ----------
chunk_list = [
    {"chunk_id": "d1-c000", "location": "policy.docx, page 1",
     "text": "Version 3.2. Document owner: Chief Information Security Officer (CISO). "
             "Approved by Daniel Okafor, CFO, on 28 October 2026."},
    {"chunk_id": "d1-c001", "location": "policy.docx, page 4",
     "text": "This policy is reviewed at least every 12 months and after any significant change."},
]
chunks = [(c, nodes._normalise(c["text"])) for c in chunk_list]
by_id = {c["chunk_id"]: (c, text) for c, text in chunks}


def found(asks, given, table_check=None):
    r = {"asks": asks, "found": given} | ({"table_check": table_check} if table_check else {})
    return {f["ask"]: f for f in nodes._check_found(r, by_id, chunks, [])}


out = found(["Approver (name, role)", "Approval date or signature", "Version"], [
    {"ask": "Approval date or signature", "value": "28 Oct 2026", "chunk_id": "d1-c000"},
    {"ask": "approver (name, role)", "value": "Daniel Okafor, CFO", "chunk_id": "d1-c000"},
    {"ask": "Something else", "value": "x", "chunk_id": None},
])
check("one entry per ask, in the catalog's order, unknown ask dropped",
      list(out) == ["Approver (name, role)", "Approval date or signature", "Version"], str(list(out)))
check("a name and role in the passage: verified", out["Approver (name, role)"]["status"] == "verified")
check("a shortened month: verified", out["Approval date or signature"]["status"] == "verified")
check("a missing ask: Not stated", out["Version"]["value"] == nodes.NOT_STATED and out["Version"]["status"] == "not_stated")
check("the location comes from the passage", out["Approver (name, role)"]["location"] == "policy.docx, page 1")

out = found(["Review frequency", "Owner", "Version"], [
    {"ask": "Review frequency", "value": "Every 12 months", "chunk_id": "d1-c000"},  # wrong chunk named
    {"ask": "Owner", "value": "Priya Nair", "chunk_id": "d1-c000"},
    {"ask": "Version", "value": "4.1", "chunk_id": "d1-c000"},
])
check("facts in another passage: verified there", out["Review frequency"]["status"] == "verified"
      and out["Review frequency"]["location"] == "policy.docx, page 4", str(out["Review frequency"]))
check("an invented name: unverified", out["Owner"]["status"] == "unverified")
check("an invented number: unverified", out["Version"]["status"] == "unverified")

out = found(["Review frequency", "Executive accountable for security"], [
    {"ask": "Review frequency", "value": "Annually", "chunk_id": "d1-c001"},
    {"ask": "Executive accountable for security", "value": "The CISO", "chunk_id": "d1-c000"},
])
check("nothing to check: unchecked", out["Review frequency"]["status"] == "unchecked")
check("an acronym in the passage: verified", out["Executive accountable for security"]["status"] == "verified")
out = found(["End-of-life components"], [{"ask": "End-of-life components", "value": "3 of 40 components",
                                          "chunk_id": None}],
            table_check={"rows_checked": 40, "flagged_count": 3})
check("counts made by the table check: verified", out["End-of-life components"]["status"] == "verified")
# Labels as the model really wrote them (2026-12-24 run): a copied full stop, numbering, two asks in one entry
out = found(["Executive accountable for security", "Version"], [
    {"ask": "Executive accountable for security.", "value": "The CISO", "chunk_id": "d1-c000"},
    {"ask": '2. "Version"', "value": "3.2", "chunk_id": "d1-c000"},
])
check("a label with a full stop or numbering still matches",
      out["Executive accountable for security"]["status"] == "verified" and out["Version"]["value"] == "3.2",
      str(out))
out = found(["Approver (name, role)", "Approval date or signature"], [
    {"ask": "Approver (name, role) | Approval date or signature.", "value": "Daniel Okafor, CFO, 28 October 2026",
     "chunk_id": "d1-c000"}])
check("one entry for 'A | B' answers both asks",
      all(f["status"] == "verified" for f in out.values()) and len(out) == 2, str(out))
out = found(["Version"], [{"ask": "Version", "value": "Not stated.", "chunk_id": None}])
check("'Not stated.' is not a value", out["Version"]["status"] == "not_stated")

# ---------- The findings table ----------
result = {"precheck_id": "GEN-APPROVAL", "title": "Approved <b>by</b> management", "requirement": "General",
          "verdict": "fail", "injection_suspected": True, "found": [
              {"ask": "Approver", "value": "<script>alert(1)</script>", "status": "unverified", "location": "p.1"},
              {"ask": "Approval date", "value": "Not stated", "status": "not_stated", "location": None}]}
page = ui.findings_table([result])
check("document text is escaped", "<script>" not in page and "&lt;script&gt;" in page and "<b>by</b>" not in page)
check("the check's cells span its asks", page.count('rowspan="2"') == 3, f"{page.count('rowspan')} spans")
check("Not stated and unverified are marked", 'class="pc-ns"' in page and ui.NOT_FOUND_NOTE in page)
check("a possible injection shows by the verdict", "possible prompt injection" in page)
old = ui.findings_table([{"precheck_id": "ISP-02", "title": "Reviewed at least every 12 months", "requirement": "12.1.2",
                          "verdict": "pass", "evidence_quote": "reviewed at least every 12 months", "location": "p.4"}])
check("a review from before the asks: one row, the title and the quote",
      "Reviewed at least every 12 months" in old and "reviewed at least every 12 months" in old and "rowspan" not in old)
check("found_summary joins the values", ui.found_summary(result).startswith("Approver: <script>"))

# ---------- The register view ----------
table = {"table_id": "d1-t0", "file_name": "assets.xlsx", "location": "sheet Assets", "rows": [
    ["Asset", "Use", "OS", "EOL", "Notes"],
    ["web-01", "Payment page", "Ubuntu 24.04", "2029-04-30", ""],
    ["db-02", "", "Windows Server 2012", "2023-10-10", "legacy"],
    ["Asset", "Use", "OS", "EOL", "Notes"],  # the header repeated on a new page
    ["fw-03", "Perimeter firewall", "PAN-OS 11", "2028-01-01", ""],
]}
tmap = {"header_row": 0, "columns": {"component": 0, "function": 1, "software": 2, "eol_date": 3, "plan": None}}
findings = {"INV-01": {"explain": "components with no function or use recorded",
                       "tables": [{"table_id": "d1-t0", "flagged_rows": [2], "flagged": [{"row_no": 2}]}]},
            "INV-02": {"explain": "end-of-life or unsupported components with no remediation plan",  # an older review
                       "tables": [{"table_id": "d1-t0", "flagged": [{"row_no": 2}]}]},
            "VS-01": {"explain": "other table", "tables": [{"table_id": "d2-t0", "flagged_rows": [1]}]}}
flags = ui.register_flags("d1-t0", findings)
rows = ui.register_rows(table, tmap, list(tmap["columns"]), flags)
check("one row per item, the repeated header skipped", [r["Row"] for r in rows] == [1, 2, 4], str([r["Row"] for r in rows]))
check("columns titled by role, in order", list(rows[0]) == ["Row", "Component", "Function", "Software", "End of life",
                                                             "Flagged by"], str(list(rows[0])))
check("every check that flagged a row is named on it (flagged_rows, or the older list)",
      rows[1]["Flagged by"].startswith("INV-01:") and "INV-02:" in rows[1]["Flagged by"] and not rows[0]["Flagged by"])
check("another table's flags don't leak in", all("VS-01" not in r["Flagged by"] for r in rows))
wide = ui.register_rows(table, tmap, list(tmap["columns"]), flags, all_columns=True)
check("All columns adds the unmapped ones", wide[1].get("Notes") == "legacy", str(list(wide[1])))

print("\nAll checks passed" if not failures else f"\n{len(failures)} check(s) failed")
sys.exit(1 if failures else 0)
