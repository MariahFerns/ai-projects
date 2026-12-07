"""Jira tickets for approved thumbs-down fixes. Used by the MCP tool create_jira_ticket and by the
thumbs-down page's "Create Jira ticket" button, so both create exactly the same ticket.

The rules of a safe write:
    - Only for analyses a person APPROVED (status 'approved') whose fix is something to do (not no_action).
    - Idempotent: the ticket's key is stored on the analysis, so asking again returns that ticket instead of
      creating a duplicate. Clients may retry a write after a timeout; that must never double the work.
    - Dry run without Jira settings (JIRA_URL, JIRA_EMAIL, JIRA_API_TOKEN, JIRA_PROJECT_KEY): returns the
      ticket it WOULD create, so the flow can be tried and tested without a Jira site.

Jira Cloud REST API v3: POST /rest/api/3/issue, basic auth with the account e-mail and an API token.
The description must be Atlassian Document Format (ADF): JSON paragraphs, not plain text.
"""

import httpx

from config import JIRA_API_TOKEN, JIRA_EMAIL, JIRA_ISSUE_TYPE, JIRA_PROJECT_KEY, JIRA_URL
from storage import pg_records as records


class TicketError(ValueError):
    """A request we refuse on purpose (unknown or unapproved analysis): its message is safe to show."""


def configured() -> bool:
    return all([JIRA_URL, JIRA_EMAIL, JIRA_API_TOKEN, JIRA_PROJECT_KEY])


def _paragraph(label: str, text) -> dict:
    """One ADF paragraph: a bold label, then the text."""
    return {"type": "paragraph", "content": [
        {"type": "text", "text": f"{label}: ", "marks": [{"type": "strong"}]},
        {"type": "text", "text": str(text or "-")},
    ]}


def ticket_fields(a: dict) -> dict:
    """The Jira issue for one analysis (joined with its 👎): summary, description, labels."""
    summary = f"[PCI precheck] {a['precheck_id']}: {a['root_cause']} -> {a['fix_type']}"
    description = {"type": "doc", "version": 1, "content": [
        _paragraph("Precheck", f"{a['precheck_id']} on {a['file_name']} ({a.get('doc_type') or 'unknown type'})"),
        _paragraph("Agent said", f"{a['llm_verdict']}: {a.get('llm_reason') or ''}"),
        _paragraph("Assessor says", f"{a['correct_verdict']}: {a.get('assessor_reason') or ''}"),
        _paragraph("Root cause", f"{a['root_cause']} (thumbs-down justified: {a['justified']})"),
        _paragraph("Fix", f"{a['fix_type']}: {a.get('fix_details') or ''}"),
        _paragraph("Proposed text", a.get("fix_proposed_text")),
        _paragraph("Review", f"thread {a['thread_id']}, analysis #{a['id']}, approved by {a.get('decided_by')}"),
    ]}
    return {
        "project": {"key": JIRA_PROJECT_KEY or "PROJECT"},
        "issuetype": {"name": JIRA_ISSUE_TYPE},
        "summary": summary[:250],  # Jira's limit is 255
        "description": description,
        "labels": ["pci-precheck", f"fix-{a['fix_type']}"],
    }


def create_ticket_for_analysis(analysis_id: int) -> dict:
    """Creates (or returns the existing) Jira ticket for an approved analysis.
    Returns {"status": "created" | "exists" | "dry_run", "key", "url", "summary"}."""
    a = records.get_thumbs_down_analysis(analysis_id)
    if a is None:
        raise TicketError(f"No thumbs-down analysis with id {analysis_id}.")
    if a["status"] != "approved":
        raise TicketError(f"Analysis {analysis_id} is '{a['status']}': only approved fixes get a ticket.")
    if a["fix_type"] == "no_action":
        raise TicketError(f"Analysis {analysis_id} recommends no action: nothing to ticket.")
    if a.get("jira_key"):  # idempotent: the ticket already exists
        return {"status": "exists", "key": a["jira_key"], "url": a["jira_url"],
                "summary": ticket_fields(a)["summary"]}

    fields = ticket_fields(a)
    if not configured():
        return {"status": "dry_run", "key": None, "url": None, "summary": fields["summary"],
                "note": "Set JIRA_URL, JIRA_EMAIL, JIRA_API_TOKEN and JIRA_PROJECT_KEY to create it for real.",
                "fields": fields}

    response = httpx.post(f"{JIRA_URL}/rest/api/3/issue", json={"fields": fields},
                          auth=(JIRA_EMAIL, JIRA_API_TOKEN), timeout=20)
    if response.status_code >= 400:
        # Jira explains bad fields (unknown project, issue type, ...) in errorMessages / errors
        raise TicketError(f"Jira refused the ticket ({response.status_code}): {response.text[:300]}")
    key = response.json()["key"]
    url = f"{JIRA_URL}/browse/{key}"
    records.set_jira_ticket(analysis_id, key, url)
    return {"status": "created", "key": key, "url": url, "summary": fields["summary"]}
