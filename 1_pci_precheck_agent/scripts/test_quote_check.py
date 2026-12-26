r"""Tests the evidence quote check (agent/nodes._quote_found), above all its table rule: quotes made of table cells
that the LLM rearranged. No LLM calls, no database.

    .venv\Scripts\python scripts\test_quote_check.py

The texts are the OCR of samples/fw_rules_good.png and a Word table like samples/sat_records.docx, as the chunker
writes them. The two quotes the check refused on 2026-12-04 (FW-01, FW-05) are the first two cases.
Exit code 1 if a check fails.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import nodes  # noqa: E402
from agent.nodes import _normalise, _quote_found  # noqa: E402

FIREWALL = (
    "Bluepeak Payments Ltd - FW-CDE-01 security rules\n| - |\n| 10, Name = Payments in. 10, Source = LB-DMZ "
    "10.10.1.0/28. 10, Destination = PAY-GW 10.20.5.10. 10, Service = TCP 443. 10, Action = allow. 10, Comment = "
    "CHG-2291 card payments from the load balancer. 20, Name = Acquirer out. 20, Source = CDE-APP 10.20.5.0/24. "
    "20, Destination = ACQUIRER 203.0.113.50. 20, Service = TCP 443. 20, Action = allow. 20, Comment = CHG-2304 "
    "authorisation requests to the acquirer. 30, Name = CDE DNS. 30, Source = CDE-APP 10.20.5.0/24. 30, "
    "Destination = DNS 10.30.0.53. 30, Service = UDP 53. 30, Action = allow. 30, Comment = CHG-2310 internal name "
    "resolution. 40, Name = Admin SSH. 40, Source = MGMT 10.30.0.0/24. 40, Service = TCP 22. 40, Action = allow. "
    "666, Name = Default deny. 666, Source = any. 666, Destination = any. 666, Service = any. 666, Action = deny. |")
WORD_TABLE = ("Bluepeak Payments Ltd - Security Awareness Training Programme and Records 2026\nVersion, Value = 1.3. "
              "Document owner, Value = HR and Security. Approved by, Value = Daniel Okafor, Chief Executive Officer. "
              "Date, Value = 10 January 2026")
# Row labels with dots, as in sat_records.docx and isp_clean.docx
PEOPLE = ("Bluepeak Payments Ltd - Security Awareness Training Programme and Records 2026\n4. Completion records\n"
          "A. Mensah, Role = Payments engineer. A. Mensah, Start date = 3 March 2025. A. Mensah, Training completed = "
          "14 February 2026. L. Novak, Role = Support analyst. L. Novak, Start date = 12 May 2026. L. Novak, Training "
          "completed = 15 May 2026")
REVISIONS = ("Bluepeak Payments Ltd - Information Security Policy\n6. Revision history\nVersion, Value = Date. 3.0, "
             "Value = 2 February 2024. 3.1, Value = 20 February 2025. 3.2, Value = 15 March 2026")
PROSE = "The firewall allows TCP 443 from LB-DMZ to PAY-GW for card payments. Default deny applies to the rest."

CASES = [
    # (name, quote, text, should be found)
    ("FW-01 on 2026-12-04: one row's cells with the row numbers dropped",
     "Source = LB-DMZ 10.10.1.0/28. Destination = PAY-GW 10.20.5.10. Service = TCP 443. Action = allow.",
     FIREWALL, True),
    ("FW-05 on 2026-12-04: one labelled cell from each row",
     "10, Service = TCP 443. 20, Service = TCP 443. 30, Service = UDP 53. 40, Service = TCP 22.", FIREWALL, True),
    ("a continuous stretch, as before", "10, Service = TCP 443. 10, Action = allow.", FIREWALL, True),
    ("labelled cells joined with '...'", "40, Service = TCP 22. 40, Action = allow. ... 666, Service = any. "
     "666, Action = deny.", FIREWALL, True),
    ("unlabelled cells of the deny rule", "Source = any. Destination = any. Action = deny", FIREWALL, True),
    ("a Word table's labelled cells out of order", "Date, Value = 10 January 2026. Version, Value = 1.3",
     WORD_TABLE, True),
    ("a value with a comma inside", "Approved by, Value = Daniel Okafor, Chief Executive Officer", WORD_TABLE, True),
    ("a row label with a dot, cells skipped", "A. Mensah, Role = Payments engineer. A. Mensah, Training completed = "
     "14 February 2026", PEOPLE, True),
    ("one person's cells without the label", "Start date = 12 May 2026. Training completed = 15 May 2026",
     PEOPLE, True),
    ("labels that are version numbers", "3.2, Value = 15 March 2026. 3.0, Value = 2 February 2024", REVISIONS, True),
    ("2026-12-10: a bold header cell quoted without Docling's ** marks",
     "Version / owner, Recorded value = Version 4.0 | Owner: Nerissa Vale, Security Governance Manager.",
     "Information Security Policy\nVersion / owner, **Recorded value** = Version 4.0 | Owner: Nerissa Vale, Security "
     "Governance Manager. Review record, **Recorded value** = Reviewed on 04 Dec 2026.", True),
    ("REFUSED, 2026-12-10: two sentences joined with words dropped (a paraphrase, not a quote)",
     "External payment communications are coordinated by Incident Commander with Legal and Privacy Liaison; "
     "notification directory includes Oriole Card Network and Keystone Tide Acquiring.",
     "External payment communications are coordinated by the Incident Commander with the Legal and Privacy "
     "Liaison. The current notification directory includes Oriole Card Network and Keystone Tide Acquiring.", False),
    # What must still be refused
    ("REFUSED: unlabelled cells stitched from two rows (row 10's source, row 666's action)",
     "Source = LB-DMZ 10.10.1.0/28. Action = deny.", FIREWALL, False),
    ("REFUSED: a labelled cell with the wrong row", "20, Service = TCP 22.", FIREWALL, False),
    ("REFUSED: a labelled cell with a changed value", "10, Action = deny.", FIREWALL, False),
    ("REFUSED: an invented column", "10, Logging = enabled.", FIREWALL, False),
    ("REFUSED: right cells, but a row that doesn't exist", "50, Service = TCP 443.", FIREWALL, False),
    ("REFUSED: unlabelled cells that no single row has", "Service = TCP 443. Destination = DNS 10.30.0.53",
     FIREWALL, False),
    ("REFUSED: a Word-table date that isn't there (one digit off)", "Date, Value = 10 January 2025", WORD_TABLE,
     False),
    ("REFUSED: one person's start date with another's training date, unlabelled",
     "Start date = 3 March 2025. Training completed = 15 May 2026", PEOPLE, False),
    ("REFUSED: a labelled cell under the other person", "L. Novak, Role = Payments engineer", PEOPLE, False),
    ("REFUSED: rearranged cells with a cut-off value (part of an IP address)",
     "Source = LB-DMZ 10.10.1. Action = allow", FIREWALL, False),
    ("REFUSED: a version's date swapped", "3.1, Value = 15 March 2026", REVISIONS, False),
    ("a typo in a word still passes (the 85% rule)", "CHG-2291 card payments from the load balancr", FIREWALL, True),
    ("REFUSED: an IP address with its last digit changed (97% match: passed before the digits rule)",
     "20, Destination = ACQUIRER 203.0.113.51", FIREWALL, False),
    ("REFUSED: prose quote that isn't in the text", "The firewall denies all inbound traffic.", PROSE, False),
    ("prose still works as before", "allows TCP 443 from LB-DMZ to PAY-GW", PROSE, True),
    ("REFUSED: cells quoted against prose (no table there)", "Service = TCP 443. Action = allow.", PROSE, False),
]


# The real chunks of fw_rules_good.png: the table is cut inside row 40, and d1-c002 starts by repeating the end of
# d1-c001 (the chunker's "continues" overlap)
FW_CHUNKS = [
    ("d1-c001", "Bluepeak Payments Ltd - FW-CDE-01 security rules\n| - |\n| 10, Name = Payments in. 10, Source = LB-DMZ "
     "10.10.1.0/28. 10, Destination = PAY-GW 10.20.5.10. 10, Service = TCP 443. 10, Action = allow. 20, Name = "
     "Acquirer out. 20, Service = TCP 443. 20, Action = allow. 30, Name = CDE DNS. 30, Service = UDP 53. 30, Action "
     "= allow. 30, Comment = CHG-2310 internal name resolution. 40, Name = Admin SSH. 40, Source = MGMT"),
    ("d1-c002", "Bluepeak Payments Ltd - FW-CDE-01 security rules\n…Service = UDP 53. 30, Action = allow. 30, Comment = "
     "CHG-2310 internal name resolution. 40, Name = Admin SSH. 40, Source = MGMT | - |\n 10.30.0.0/24. 40, "
     "Destination = CDE-APP 10.20.5.0/24. 40, Service = TCP 22. 40, Action = allow. 666, Name = Default deny. 666, "
     "Service = any. 666, Action = deny |"),
    ("d2-c000", "Bluepeak Payments Ltd - FW-CDE-02 security rules\n| - |\n| 10, Name = Backups out. 10, Service = TCP "
     "22. 10, Action = allow |"),
]
GRAPH_CASES = [
    # (name, quote, the LLM's chunk id, verified?)
    ("FW-05's quote across the chunk cut (rows 10-30 in c001, row 40 in c002) is verified",
     "10, Service = TCP 443. 20, Service = TCP 443. 30, Service = UDP 53. 40, Service = TCP 22.", "d1-c001", True),
    ("REFUSED: cells taken from two files of a package (file 2's row 10 service as if file 1's)",
     "Name = Payments in. Service = TCP 22.", "d1-c001", False),
    ("REFUSED: a row-40 cell that isn't there, across the cut", "40, Service = TCP 23.", "d1-c002", False),
]


# Chunks like incident_response_plan_v3.docx's (2026-12-12): the review date is in the document control table
# (c000), the tabletop exercise in section 6 (c007); d2 is a second file of the package
IRP_CHUNKS = [
    ("d1-c000", "Incident Response Plan\nVersion / owner, **Recorded value** = Version 3.2 | Owner: Rhys Calder, "
     "Incident Readiness Manager. Review date, **Recorded value** = Reviewed on 06 Dec 2026. Management approval, "
     "**Recorded value** = Approved by Chief Operating Officer Sera Vann on 06 Dec 2026."),
    ("d1-c002", "2. Response roles and communications\nIncident Commander, **Named primary** = Rhys Calder. Incident "
     "Commander, **Contact / responsibility** = <EMAIL_ADDRESS>; coordinates decisions and incident log.. Business "
     "Continuity Lead, **Named primary** = Nadia Fen."),
    ("d1-c007", "6. Testing and review\nA cross-functional tabletop exercise was completed on 22 Oct 2026. Lessons "
     "learned were added to the plan."),
    ("d2-c000", "Tabletop exercise report\nA ransomware scenario was walked through on 14 Nov 2026."),
]
IRP_CASES = [
    ("IRP-04 on 2026-12-12: two pieces joined with '...' from two chunks of one file are verified",
     "Review date, **Recorded value** = Reviewed on 06 Dec 2026...A cross-functional tabletop exercise was "
     "completed on 22 Oct 2026.", None, True),
    ("IRP-01 on 2026-12-12: table rows (with '..' inside, the masked email) ... a paragraph from another chunk",
     "Incident Commander, **Named primary** = Rhys Calder. Incident Commander, **Contact / responsibility** = "
     "<EMAIL_ADDRESS>; coordinates decisions and incident log.. Business Continuity Lead, **Named primary** = "
     "Nadia Fen ... Lessons learned were added to the plan.", None, True),
    ("REFUSED: pieces from two chunks, one with a changed date (22 Oct 2025)",
     "Reviewed on 06 Dec 2026 ... A cross-functional tabletop exercise was completed on 22 Oct 2025.", None, False),
    ("REFUSED: pieces from two files of a package (the review date in d1, the exercise in d2)",
     "Reviewed on 06 Dec 2026 ... A ransomware scenario was walked through on 14 Nov 2026.", None, False),
    ("REFUSED: one piece that isn't in any chunk", "Reviewed on 06 Dec 2026 ... The plan is tested every quarter.",
     None, False),
]


def graph_check(quote: str, chunk_id: str | None, chunks: list = FW_CHUNKS) -> dict:
    """verify_evidence on one pass answer, over the chunks above (the node the graph runs, no LLM)."""
    state = {"chunks": [{"chunk_id": cid, "doc_id": cid.split("-")[0], "text": text, "location": cid}
                        for cid, text in chunks],
             "prechecks": [{"id": "FW-05"}],
             "results": [{"precheck_id": "FW-05", "verdict": "pass", "reason": "r", "evidence_quote": quote,
                          "evidence_chunk_id": chunk_id, "retrieved": []}]}
    return nodes.verify_evidence(state)["checked_results"][0]


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    failures = []
    for name, quote, text, expected in CASES:
        found = _quote_found(_normalise(quote), _normalise(text))
        ok = found == expected
        print(f"{'PASS' if ok else 'FAIL'}  {name}" + ("" if ok else f"  (found={found})"))
        if not ok:
            failures.append(name)
    print("\nverify_evidence (the graph node), on the real chunks of fw_rules_good.png and a second file:")
    for name, quote, chunk_id, expected in GRAPH_CASES:
        r = graph_check(quote, chunk_id)
        ok = r["evidence_verified"] == expected and (r["verdict"] == "pass") == expected
        print(f"{'PASS' if ok else 'FAIL'}  {name}  (verdict {r['verdict']}, location {r['location']})")
        if not ok:
            failures.append(name)
    print("\nverify_evidence: a quote's '...' pieces from different chunks of one file (incident_response_plan_v3):")
    for name, quote, chunk_id, expected in IRP_CASES:
        r = graph_check(quote, chunk_id, IRP_CHUNKS)
        ok = r["evidence_verified"] == expected and (r["verdict"] == "pass") == expected
        print(f"{'PASS' if ok else 'FAIL'}  {name}  (verdict {r['verdict']}, location {r['location']})")
        if not ok:
            failures.append(name)
    name = "the location is the first piece's chunk when the LLM named none (IRP-04: d1-c000)"
    location = graph_check(IRP_CASES[0][1], None, IRP_CHUNKS)["location"]
    print(f"{'PASS' if location == 'd1-c000' else 'FAIL'}  {name}  ({location})")
    if location != "d1-c000":
        failures.append(name)
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
