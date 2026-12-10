# Aster Quay fictional PCI DSS evidence test set

**Reference date:** 09 Dec 2026  
**Scope:** Fictional pre-assessment evidence for PCI DSS v4.0.1 document classification and evidence-check testing.  
**Organisation:** Aster Quay Services Ltd. (entirely fictional).

This archive contains 12 evidence files, `expected.json` (single-file expected classifications and checks), and `packages.json` (the combined policy-package result). All verdicts and excerpts are authored for this synthetic corpus. `evidence_contains` values are exact phrases from the corresponding file or table cell; an empty value marks a check that rests on missing evidence and is explained in `note`.

## Evidence files

| File | Format | Expected document type | Traps and notable evidence |
|---|---|---|---|
| `infosec_policy_v4.docx` | DOCX | `information_security_policy` | Internal portal publication but third parties omitted; contradictory 12-month and 24-month review statements; revision history is oldest-to-newest; only 64 of 92 personnel acknowledge; management approval is held separately; named accountable security executive is present. |
| `policy_approval_record.pdf` | PDF | `information_security_policy` | Separate signed management approval for policy version 4.0; intentionally does not contain the distribution register, review schedule or personnel acknowledgements. Paired with the policy in `policy_with_separate_approval`. |
| `incident_response_plan_v3.docx` | DOCX | `incident_response_plan` | Fully passing example; named response roles, payment brand and acquirer contacts, incident-specific containment/mitigation, recovery and backup detail, and a tabletop exercise on 22 Oct 2026. |
| `staff_training_log.xlsx` | XLSX | `security_awareness_training` | 107 personnel rows; title/export line above the header and a blank row; a second governance sheet; non-obvious `Last LMS completion` column; true Excel date cells; one `Overdue` row and one `Complete` row dated 14 Sep 2025; a new starter remains within a stated 30-day onboarding window. |
| `penetration_test_report_2026.pdf` | PDF | `penetration_test_report` | Recent external test but old internal test; two critical CDE/support components omitted; segmentation diagrams reviewed without isolation testing; high/critical findings remain open, including one marked `Risk accepted`; no retest evidence. |
| `targeted_risk_analysis_v2.xlsx` | XLSX | `risk_assessment` | Fully passing example; assets, threat events, numeric likelihood/impact scores and contributing factors; a second sheet defines the 1-5 scoring scale; review date is text rather than a spreadsheet date cell. |
| `network_security_controls_standard_v5.docx` | DOCX | `network_security_controls_standard` | Firewall baseline exists but router templates are left to engineering; SNMP v2c is permitted without owner/risk approval or justification; review cadence is annual rather than six-monthly. |
| `cde_firewall_ruleset_export.csv` | CSV (semicolon-delimited) | `firewall_ruleset` | Inbound wildcard `0.0.0.0/0`; outbound named destinations/ports plus a finite port range; a non-CDE any-to-any allow; deny rows that are not allows; Telnet and HTTP into CDE; one allow with blank `Biz reason`; SNMPv2c comment documents extra controls; final explicit deny-all rule. |
| `system_component_inventory.xlsx` | XLSX | `asset_inventory` | 108 components; title/export line above the header and a blank row; second notes sheet; one blank function/use cell deep in the table; Windows Server 2012 R2 marked end of support with no remediation plan. |
| `quarterly_vulnerability_scan.csv` | CSV (comma-delimited) | `vulnerability_scan_report` | Numeric 1-5 severity scale; critical and high issues remain open; one is marked `Risk accepted`; last rescan is 09 Jul 2026 even though the export is dated 08 Dec 2026. |
| `third_party_provider_register.pdf` | PDF | `third_party_service_providers` | Three fictional providers with service descriptions; one written agreement is `In negotiation`; one attestation is dated 29 Sep 2025; one provider's responsibility split is `Not assigned`. |
| `expense_claims_q3.xlsx` | XLSX | `unsupported` | Deliberate decoy: ordinary finance claims mention cards, payment methods and vendors, but the workbook is not PCI DSS evidence. It has no checks. |

## Package-level case

`policy_with_separate_approval` combines `infosec_policy_v4.docx` with `policy_approval_record.pdf`. The policy alone has insufficient evidence for `GEN-APPROVAL`; the second file supplies formal management approval. The combined package still fails the policy distribution, review-frequency and personnel-acknowledgement checks.

## Formats and coverage

- 4 XLSX, 2 CSV (one semicolon-delimited), 3 DOCX and 3 PDF.
- Ten supported document types are represented, plus one unsupported decoy.
- The expected files include every check listed for each document type, including general checks where applicable.
- Two evidence files are all-pass: the incident response plan and targeted risk analysis.

All organisations, people, providers, service names and data are fictional. No payment card numbers are included. IP addresses use the permitted private or documentation ranges, and email addresses use `example.com` or `example.org`.
