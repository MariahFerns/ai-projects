"""The one WRITE tool: a Jira ticket for an approved thumbs-down fix. Scope precheck:write (staff tools).

What makes a write tool safe to offer an AI client:
    - its own scope, so read-only tokens never see it;
    - annotations that tell the client it changes something outside this server (readOnlyHint False,
      openWorldHint True), so clients ask the user before calling it;
    - idempotent (idempotentHint True): calling it twice returns the same ticket, never a duplicate;
    - it acts only on fixes a person already approved: the AI can't decide on its own what becomes a ticket.
"""

from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from pydantic import Field

from components import jira
from mcp_server.common import WRITE_SCOPE

WRITE = {"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": True}


def create_jira_ticket(
    analysis_id: Annotated[int, Field(ge=1, description="The thumbs-down analysis id (approved ones only)")],
) -> dict:
    """Create a Jira ticket for an APPROVED thumbs-down fix (the precheck, what the agent and the assessor said,
    the root cause and the fix to make). If the analysis already has a ticket, returns that one instead.
    Returns status (created / exists / dry_run), the ticket key and its URL."""
    try:
        return jira.create_ticket_for_analysis(analysis_id)
    except jira.TicketError as e:
        raise ToolError(str(e)) from e  # a refusal the client should see (not masked like unexpected errors)


def register(mcp: FastMCP) -> None:
    mcp.tool(create_jira_ticket, annotations=WRITE, tags={"write"}, auth=require_scopes(WRITE_SCOPE))
