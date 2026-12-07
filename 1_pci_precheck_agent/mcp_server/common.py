"""Values shared by the server (server.py), its tool modules (tools/) and the token script (scripts/mcp_tokens.py).

Kept in their own module so the tool modules can import them without importing server.py (which creates the
server, and runs as __main__ when a client starts it: importing it again would build a second server).
"""

import os

# Token claims the server checks. In a company the issuer would be the identity provider (Entra ID, Okta, ...).
JWT_ISSUER = os.getenv("MCP_JWT_ISSUER", "pci-precheck-token-issuer")
JWT_AUDIENCE = os.getenv("MCP_JWT_AUDIENCE", "pci-precheck-mcp")

# ---------- scopes: what a token may do ----------
# Every token has READ. The other three unlock one gated tool each and are for STAFF tools, never AI clients
# (apart from ANALYTICS, which may be granted to an AI client deliberately). The real control is who gets a
# token with them: in a company, the identity provider never grants them to the AI app's registration.
READ_SCOPE = "precheck:read"            # the 5 read-only tools, the resources and the prompt
FEEDBACK_SCOPE = "precheck:feedback"    # get_assessor_feedback: internal assessor ratings and reasons
WRITE_SCOPE = "precheck:write"          # create_jira_ticket: creates tickets in Jira
ANALYTICS_SCOPE = "precheck:analytics"  # run_analytics_sql: read-only SQL over the analytics views
SCOPES = {"read": READ_SCOPE, "feedback": FEEDBACK_SCOPE, "write": WRITE_SCOPE, "analytics": ANALYTICS_SCOPE}

# Tool annotations are hints for the client. readOnlyHint = never changes anything (clients may call it
# without asking the user each time); openWorldHint = False: only this project's own data.
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
