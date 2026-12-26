"""Graph state. Each node returns only the keys it changes.

The state is the shared "notebook" of one review: nodes never call each other, they read the state
and return a dict with the keys they want to set; LangGraph merges that dict into the state.
After every step the whole state is saved to Postgres (the checkpoint), which is what lets a review
pause for a person and resume later.

Read the keys top to bottom: they're grouped by the node that writes them, in the order the nodes run.
"""

import operator
from typing import Annotated, Optional, TypedDict


# total=False: no key is required. Keys appear as the run goes on (chunks after load_document,
# results after the checks, ...), so at the start the state holds only files and file_name.
class PrecheckState(TypedDict, total=False):
    # Input (given by the app or a script when the graph starts): the evidence package
    files: list[dict]  # [{"path", "name"}, ...]: one or more files submitted together
    file_name: str  # display name of the package, e.g. "policy.docx + approval.pdf"

    # load_document (Docling, every file)
    thread_id: str  # this review's id (from the run config), used to search its chunks in pgvector
    documents: list[dict]  # [{"doc_id", "position", "file_name", "n_chunks", "classification"}] per file
    chunks: list[dict]  # [{"chunk_id", "doc_id", "file_name", "page", "headings", "location", "text", "suspicious"}]
    quarantine: Optional[dict]  # set when the upload contains card data: nothing is processed (guardrails)
    secrets_masked: dict  # {file name: ["PASSWORD", "API_KEY", ...]}: secrets masked before any LLM saw them
    # one entry per uploaded picture: what the vision model saw after OCR, or why it wasn't sent (components/vision.py)
    visual_findings: list[dict]
    # (the chunks' vectors are NOT in the state: index_document stores them in Postgres with pgvector)
    # every table of every file as plain rows (components/tables.py), masked like the chunks; checked row by row
    tables: list[dict]  # [{"table_id": "d1-t0", "file_name", "location", "page", "rows": [[cell, ...]], "suspicious_rows"}]

    # classify_document / confirm_doc_type (loop)
    # the package's metadata: the main file's, gaps filled from the other files, plus main_file
    classification: dict  # doc_type, confidence, organisation, document_date, version, owner, approver
    doc_type: Optional[str]
    user_doc_type: Optional[str]  # set when the uploader picks the type
    classify_attempts: int  # how many times classify_document has run (stops the loop)

    # parallel: load_prechecks || index_document || load_corrections || recall_client_history || map_tables
    prechecks: list[dict]
    table_maps: dict[str, dict]  # table_id -> {"header_row", "columns": {role: column index}, "dropped"}
    corrections: dict[str, list[dict]]  # precheck_id -> recent assessor corrections
    client_history: list[dict]  # earlier reviews of the same client (runs.client_id, agent/memory.py), newest first

    # plan_checks: each check's table_rule run over every row of the mapped tables (components/table_rules.py)
    table_findings: dict[str, dict]  # precheck_id -> finding (rows checked, flagged rows); no entry = no table check

    # run_precheck (one Send per precheck). operator.add collects the parallel results.
    # Annotated[..., operator.add] = a REDUCER. Without it, a returned value replaces the old one, so
    # parallel checks would overwrite each other. With it, LangGraph combines old + new: each
    # run_precheck returns {"results": [its result]} and the lists are added together.
    results: Annotated[list[dict], operator.add]

    # verify_evidence: `results` in catalog order, each with evidence_verified / location added
    checked_results: list[dict]

    # assessor_review
    review: list[dict]  # [{"precheck_id", "rating": "up"/"down", "correct_verdict", "reason", "cause", "correct_passage"}]

    # summarize: status, final verdicts (assessor corrections win), counts
    summary: dict

    # client report: request_report -> generate_report -> evaluate_report <-> revise_report -> finalize_report
    report_instructions: Optional[str]  # None = skipped; "" = default format
    report_draft: str
    report_revisions: int
    report_checks: list[dict]  # one entry per evaluation round (reset by generate_report)
    report: dict  # final: markdown, revisions, rounds, remaining problems


class PrecheckTask(TypedDict, total=False):
    """What each parallel run_precheck receives through Send().

    Not the full state: each parallel task gets only what its one check needs, including only
    that check's corrections and client history."""

    precheck: dict  # one check from the catalog
    thread_id: str  # the review whose chunks to search (in pgvector)
    classification: dict  # document metadata (date, version, ...) for the prompt
    corrections: list[dict]  # past assessor corrections of this check
    history: list[dict]  # this client's earlier failures of the same precheck
    visual_findings: list[dict]  # what the vision step saw in the package's pictures (context, not evidence)
    table_finding: Optional[dict]  # this check's row-by-row table result, or None
    front_chunks: list[dict]  # each file's (and sheet's) first chunk, for checks with front_matter (GEN-DATE)
