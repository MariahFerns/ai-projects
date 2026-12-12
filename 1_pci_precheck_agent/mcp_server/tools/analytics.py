"""Read-only SQL over the analytics views, and the saved insights. Scope precheck:analytics.

Here the CLIENT's LLM writes the SQL (it reads the schema from the resource below first); this server only
checks it and runs it as the read-only analytics_reader user (agent/analytics.py). So the server needs no LLM
and no LLM key: least privilege stays as it was.

Whose rows: the token's "clients" claim (scripts/mcp_tokens.py issue ... --client ID, or --all-clients). Postgres
returns only those clients' reviews (row-level security, docker/analytics.sql). A token without the claim sees
no client's reviews (evaluation runs still): it fails closed.
"""

from typing import Annotated

import psycopg
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.auth import require_scopes
from fastmcp.server.dependencies import get_access_token
from pydantic import Field

from agent import analytics
from components.client_scope import Scope, scope_from_claims
from mcp_server.common import ANALYTICS_SCOPE, READ_ONLY


def caller_scope() -> Scope:
    """The clients the calling token may see. No token (never the case for these gated tools) = none."""
    token = get_access_token()
    return scope_from_claims(token.claims or {}) if token is not None else frozenset()


def run_analytics_sql(
    sql: Annotated[str, Field(description="One PostgreSQL SELECT over the analytics views "
                                          "(read the resource precheck://analytics/schema first)")],
) -> dict:
    """Run a read-only SQL query over the review analytics views (reviews, check_results, eval_runs) and get
    the rows back. One SELECT only; other tables, writes and system functions are refused with the reason.
    At most 500 rows. Only the reviews of the clients this token is assigned to are visible."""
    try:
        return analytics.run_sql(sql, scope=caller_scope())
    except ValueError as e:  # refused by the SQL check: tell the client why, so its LLM can fix the query
        raise ToolError(str(e)) from e
    except psycopg.errors.Error as e:  # e.g. a column that doesn't exist: also fixable by the client
        raise ToolError(f"SQL error: {str(e).splitlines()[0]}") from e


def search_insights(
    query: Annotated[str, Field(description="The topic, e.g. 'incident response plan failures'")],
    k: Annotated[int, Field(ge=1, le=10)] = 3,
) -> str:
    """Search the insights people saved from the analytics page: dated findings about the reviews (which checks
    fail, trends, shares), each found by meaning. Only findings whose numbers were checked against the data are
    returned. They are as of their date: for current numbers, run_analytics_sql with the insight's SQL."""
    found = analytics.earlier_insights(query, k, scope=caller_scope())
    if not found:
        return "No saved insights on this."
    parts = []
    for n, r in enumerate(found, start=1):
        report = r["report"]
        verified = [f["statement"] for f in report["findings"] if f["verified"]]
        parts.append("\n".join([f"[{n}] {r['created_at']:%Y-%m-%d} (match {r['score']:.2f}): {report['headline']}",
                                 *(f"- {s}" for s in verified),
                                 *(f"  caveat: {c}" for c in report.get("caveats", [])),
                                 f"  question: {r['question']}", f"  sql: {r['sql']}"]))
    return "\n\n".join(parts)


def analytics_schema() -> str:
    return analytics.SCHEMA_DOC


def register(mcp: FastMCP) -> None:
    gate = require_scopes(ANALYTICS_SCOPE)
    mcp.tool(run_analytics_sql, annotations=READ_ONLY, tags={"analytics"}, auth=gate)
    mcp.tool(search_insights, annotations=READ_ONLY, tags={"analytics"}, auth=gate)
    mcp.resource("precheck://analytics/schema", mime_type="text/plain", auth=gate,
                 description="The analytics views run_analytics_sql can query: columns and their values")(analytics_schema)
