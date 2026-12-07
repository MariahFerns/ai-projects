r"""MCP server: the precheck agent's knowledge and review results for any MCP client (FastMCP).

Why an MCP server when the agents already have tools:
    The chat and the thumbs-down analysis use LangChain @tool functions that run INSIDE this project's
    process; only this project's agents can call them. MCP (Model Context Protocol) is the open standard for
    offering tools to ANY AI client: Claude Desktop, VS Code / Copilot, Cursor, another team's agent. The
    client starts (or connects to) this server, asks what it offers, and calls it, without knowing anything
    about LangChain, pgvector or Postgres. Same code underneath: every tool here calls agent/lookups.py,
    which the chat's tools use too.

What it offers (the three MCP primitives), in mcp_server/tools/ (one module per area and risk level):
    tools      functions the client's LLM may call: search the PCI DSS standard, the remediation playbook,
               list reviews, get a review's results, search a review's documents; plus three GATED tools
               (below)
    resources  read-only data the client (or user) can attach as context: the precheck catalog, one check,
               the analytics schema
    prompts    reusable prompt templates a user picks in the client: "explain this review"

Narrow tool access, compared with a prompt rule ("never call the feedback tool"): a prompt can be talked
around (prompt injection); a tool that isn't in the caller's tools/list can't be called at all. Token scopes
decide which tools each caller sees (an AI client never sees assessor feedback or the Jira write tool), and
rate_limit.py caps each token's calls.

Read-only by default: the six tools every token gets never write, start a review or call an LLM. A review
needs a person in the loop (classification confirmation, assessor ratings) and minutes of Docling + LLM
work, which belongs in the app, not in a tool call another AI makes. Those tools are marked readOnlyHint, so
clients know they can call them without asking the user each time. The one write tool (create_jira_ticket)
is marked as NOT read-only, so clients ask before calling it.

Transports (how client and server talk):
    stdio  the client starts this file as a child process and talks over stdin/stdout (local clients:
           Claude Desktop, VS Code, the MCP Inspector). Default.
               .venv\Scripts\python mcp_server\server.py
    HTTP   a long-running REMOTE server that clients reach by URL. Streamable HTTP at /mcp. In production it
           runs in a container behind TLS and requires an access token: see mcp_server/http_app.py,
           Dockerfile.mcp and the "mcp" service in docker-compose.yml.
On stdio, stdout IS the protocol channel: nothing may print() to it, or the client sees broken messages.
Logs go to stderr (FastMCP and Python logging do that already).

Authentication: none on stdio (the user's own client starts the process on their own machine, so it runs
with their rights already). Over HTTP, anyone who can reach the URL could call it, so when a public key is
configured (MCP_JWT_PUBLIC_KEY_FILE) every request must carry a signed JWT access token with the scope
"precheck:read"; tokens are issued by scripts/mcp_tokens.py. http_app.py refuses to start without it.

Gated tools (one server, different callers): each needs one more scope, so a token without it doesn't even
see the tool. The same server serves AI clients and staff, and the token decides what each can reach:
    get_assessor_feedback  precheck:feedback   internal assessor ratings and reasons (staff only, never AI)
    create_jira_ticket     precheck:write      creates a Jira ticket for an approved thumbs-down fix
    run_analytics_sql      precheck:analytics  read-only SQL over the analytics views (no sensitive tables)
Without auth (stdio) none of them is registered at all. The other tools leave assessor ratings out for the
same reason (lookups.review_results_text).

Rate limits (HTTP only): each token gets its own budget of requests, and a tighter one for the costly tools
(analytics SQL, Jira). See mcp_server/rate_limit.py.

Needs Postgres running (docker compose up -d) and the standard + playbook ingested.
Test: .venv\Scripts\python scripts\test_mcp_server.py  (stdio; --url for a running HTTP server)
"""

import os
import sys
from pathlib import Path

# Make the project folder importable: clients start this file directly (python mcp_server\server.py),
# and then only mcp_server\ is on the import path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import anyio  # noqa: E402
from fastmcp import FastMCP  # noqa: E402
from fastmcp.server.auth.providers.jwt import JWTVerifier  # noqa: E402
from starlette.requests import Request  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402

# Re-exported for scripts/mcp_tokens.py and the tests ("from mcp_server.server import READ_SCOPE")
from mcp_server.common import (  # noqa: E402,F401
    ANALYTICS_SCOPE, FEEDBACK_SCOPE, JWT_AUDIENCE, JWT_ISSUER, READ_ONLY, READ_SCOPE, SCOPES, WRITE_SCOPE)
from mcp_server import rate_limit  # noqa: E402
from mcp_server.tools import analytics, feedback, jira, reviews, standards  # noqa: E402
from storage import pg_records as records  # noqa: E402

# ---------- authentication (HTTP only) ----------
# Tokens are JWTs signed with a PRIVATE key that stays with whoever issues them (scripts/mcp_tokens.py);
# the server holds only the PUBLIC key, so a leaked server can verify tokens but never mint new ones.
# Each token says who it's for (sub), who issued it (iss), which service it's for (aud), what it may do
# (scope) and when it expires (exp). In a company the issuer would be the identity provider (Entra ID,
# Okta, Auth0, Keycloak): swap public_key for its jwks_uri and nothing else changes.


def _auth() -> JWTVerifier | None:
    """The token check for HTTP, or None when no public key is configured (local stdio use)."""
    key_file = os.getenv("MCP_JWT_PUBLIC_KEY_FILE")
    if not key_file:
        return None
    return JWTVerifier(
        public_key=Path(key_file).read_text(encoding="utf-8"),
        issuer=JWT_ISSUER,
        audience=JWT_AUDIENCE,  # a token issued for another service is rejected here
        algorithm="RS256",
        required_scopes=[READ_SCOPE],  # every request; the gated tools need one more scope each
        base_url=os.getenv("MCP_BASE_URL"),  # the public URL, announced to clients in the auth metadata
    )


# instructions: sent to the client when it connects; many clients add it to their LLM's system prompt
mcp = FastMCP(
    name="pci-precheck",
    instructions=(
        "Access to a PCI DSS v4.0.1 evidence precheck agent: the PCI DSS standard, a remediation "
        "playbook (how clients fix common evidence gaps), and the results of evidence reviews. Use "
        "list_reviews to find a review's thread_id, then get_review_results and search_review_documents "
        "(by meaning; find_text_in_review_documents for exact words). "
        "Cite sources in plain words, e.g. '(PCI DSS 12.10.1)' or '(policy.pdf, page 2)'. "
        "If run_analytics_sql is available, read the resource precheck://analytics/schema before writing SQL."
    ),
    auth=_auth(),
    # Unexpected errors (a database timeout, a bug) reach the client only as "Error calling tool ...":
    # stack traces and connection details stay in the server's log. Errors we raise on purpose
    # (ToolError, ResourceError) still show their message, because it helps the client fix its request.
    mask_error_details=True,
)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    """Liveness + readiness for Docker / a load balancer: 200 when the database answers, 503 when not.
    Not an MCP endpoint, so it needs no token (a health check must work without credentials)."""
    try:
        await anyio.to_thread.run_sync(records._execute, "SELECT 1")  # the query is sync: run it off the loop
        return JSONResponse({"status": "ok"})
    except Exception:  # noqa: BLE001  (any failure = not ready; details stay in the log)
        return JSONResponse({"status": "database unavailable"}, status_code=503)


# ---------- the tools, resources and prompt (mcp_server/tools/) ----------
standards.register(mcp)
reviews.register(mcp)
# Gated tools: each needs one more scope, checked per request. On stdio FastMCP skips those checks (there is
# no token), so they're only registered when token verification is on: no auth -> no gated tools (fail closed).
if mcp.auth is not None:
    feedback.register(mcp)
    jira.register(mcp)
    analytics.register(mcp)
    # Per-token rate limits (mcp_server/rate_limit.py): HTTP only, since stdio has one local user and no token
    rate_limit.add_rate_limits(mcp)


if __name__ == "__main__":
    mcp.run()  # stdio, for local clients that start this file
