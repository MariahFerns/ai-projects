"""A sensitive tool: assessor feedback. Staff tokens only (scope precheck:feedback), never AI clients.

Assessor feedback (who rated what, their reasons, the thumbs-down analyses) is internal quality control.
auth=require_scopes(...) is checked per request against the caller's token: a token without the scope doesn't
see the tool in tools/list and can't call it, so an AI client never learns it exists.
"""

from typing import Annotated

from fastmcp import FastMCP
from fastmcp.server.auth import require_scopes
from pydantic import Field

from agent import lookups
from mcp_server.common import FEEDBACK_SCOPE, READ_ONLY


def get_assessor_feedback(
    thread_id: Annotated[str, Field(description="The review's id, from list_reviews")],
) -> str:
    """The assessor's thumbs up/down for each check of a review, their reasons and corrected verdicts, and
    the outcome of the thumbs-down analysis. Internal quality-control data."""
    return lookups.assessor_feedback_text(thread_id)


def register(mcp: FastMCP) -> None:
    mcp.tool(get_assessor_feedback, annotations=READ_ONLY, tags={"sensitive"}, auth=require_scopes(FEEDBACK_SCOPE))
