"""Evidence reviews: list them, read their results, search their documents; plus the precheck resources
and the explain_review prompt. Every token. No assessor ratings here: those are in feedback.py (gated)."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ResourceError
from pydantic import Field

from agent import lookups
from components import catalog
from mcp_server.common import READ_ONLY
from storage import pg_records as records


def _check_summary(check: dict) -> dict:
    return {k: check[k] for k in ("id", "title", "requirement", "question", "pass_criteria")}


def register(mcp: FastMCP) -> None:
    # ---------- tools ----------
    @mcp.tool(annotations=READ_ONLY)
    def list_reviews(limit: Annotated[int, Field(ge=1, le=100)] = 20) -> list[dict]:
        """The most recent evidence reviews made in the app, newest first: thread_id (the id the other review
        tools need), file name(s), document type, status and when it was created."""
        # A list of dicts becomes structured output: the client gets JSON it can read field by field
        return [{"thread_id": r["thread_id"], "file_name": r["file_name"], "doc_type": r["doc_type"],
                 "status": r["status"], "created_at": r["created_at"].isoformat(timespec="minutes")}
                for r in records.list_runs(limit)]

    @mcp.tool(annotations=READ_ONLY)
    def get_review_results(
        thread_id: Annotated[str, Field(description="The review's id, from list_reviews")],
        precheck_id: Annotated[str | None, Field(description='One check in detail, e.g. "ISP-02"')] = None,
    ) -> str:
        """A review's precheck results: every check's verdict and reason (agent and final, after the assessor),
        the overall status and the client report. With precheck_id: that check's evidence quote and location."""
        # No assessor ratings: they're internal feedback, served only by get_assessor_feedback (feedback.py)
        return lookups.review_results_text(thread_id, precheck_id)

    @mcp.tool(annotations=READ_ONLY)
    def search_review_documents(
        thread_id: Annotated[str, Field(description="The review's id, from list_reviews")],
        query: Annotated[str, Field(description="What to look for in the client's documents")],
        k: Annotated[int, Field(ge=1, le=10)] = 4,
    ) -> str:
        """Search the documents a client uploaded for one review. Returns the most relevant passages with their
        file name and location."""
        return lookups.evidence_passages(thread_id, query, k)

    @mcp.tool(annotations=READ_ONLY)
    def find_text_in_review_documents(
        thread_id: Annotated[str, Field(description="The review's id, from list_reviews")],
        text: Annotated[str, Field(description="Words that must ALL appear in a passage, e.g. 'approved by J. Patel'")],
        limit: Annotated[int, Field(ge=1, le=10)] = 3,
    ) -> str:
        """Plain text search (no embeddings) in the documents a client uploaded for one review: the passages that
        contain every word given, in document order. Use it to confirm whether something is in the documents at all;
        search_review_documents finds passages by meaning but can miss exact wording."""
        return lookups.evidence_text_matches(thread_id, text, limit)

    # ---------- resources ----------
    # Resources are data addressed by a URI, read by the client rather than "called" by the LLM: a user can
    # attach them to a conversation as context. A URI with {placeholders} is a resource template.
    @mcp.resource("precheck://catalog", mime_type="application/json", description=(
        "Every supported document type and the prechecks run on it (plus the common checks run on every document)"))
    def precheck_catalog() -> dict:
        data = catalog.load_catalog()
        return {
            "common_checks": [_check_summary(c) for c in data["common_checks"]],
            # common_checks per type: which of the common checks run on it (all of them when a type doesn't say)
            "document_types": [{"id": t["id"], "name": t["name"], "checks": [_check_summary(c) for c in t["checks"]],
                                "common_checks": t.get("common_checks", [c["id"] for c in data["common_checks"]])}
                               for t in data["document_types"]],
        }

    @mcp.resource("precheck://checks/{precheck_id}", mime_type="application/json",
                  description="One precheck's definition: question, pass criteria, PCI DSS requirement, search query")
    def precheck_definition(precheck_id: str) -> dict:
        data = catalog.load_catalog()
        checks = data["common_checks"] + [c for t in data["document_types"] for c in t["checks"]]
        check = next((c for c in checks if c["id"].lower() == precheck_id.lower()), None)
        if check is None:
            # ResourceError: a proper MCP error whose message the client sees (not masked)
            raise ResourceError(f"Unknown precheck {precheck_id}. Known: {', '.join(c['id'] for c in checks)}")
        return check

    # ---------- prompts ----------
    # A prompt is a template the USER picks in the client (e.g. a slash command); its arguments become a form.
    @mcp.prompt(description="Explain an evidence review to a client, with fixes for every failed check")
    def explain_review(thread_id: str, audience: Literal["client", "assessor"] = "client") -> str:
        return (
            f"Explain evidence review {thread_id} to the {audience}.\n"
            f"1. Call get_review_results with thread_id={thread_id} for the verdicts.\n"
            "2. For every check whose final verdict isn't pass, call search_remediation_playbook with its "
            "precheck_id, and search_pci_standard with its requirement, so the fix is concrete and the "
            "requirement is quoted correctly.\n"
            "3. Write a short summary: what passed, what needs fixing and exactly how, citing the documents and "
            "PCI DSS requirements in plain words. Don't invent dates, names or text the tools didn't return."
        )
