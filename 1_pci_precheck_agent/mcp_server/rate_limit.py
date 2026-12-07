"""Per-token rate limits for the remote MCP server (HTTP only; added by server.py when auth is on).

Why: tokens decide WHO may call, not HOW OFTEN. A leaked token or a client agent stuck in a loop could
otherwise hammer the server (Postgres, the embedding model, Jira) and keep a scale-to-zero replica awake.

How: FastMCP's own RateLimitingMiddleware, a token bucket. Each caller has a bucket of `burst` requests that
refills at a steady rate; a request with an empty bucket gets an MCP error instead of running. We only
supply WHO the caller is: the token's unique id (jti), so every token has its own budget and one runaway
caller can't starve the others. (Key on "sub" instead to budget per user across all their tokens.)

Two budgets, both per token:
    every MCP request      MCP_RATE_LIMIT_PER_MIN (default 120), burst MCP_RATE_BURST (30)
    the costly tools       MCP_COSTLY_RATE_LIMIT_PER_MIN (20), burst MCP_COSTLY_RATE_BURST (10), shared by
                           run_analytics_sql (real SQL) and create_jira_ticket (an outside API)

Limits of this approach: the buckets live in this process's memory, so they reset on restart and aren't
shared between replicas (fine with one worker and Azure's max 1 replica). With several replicas, put the
limit in a gateway (Azure API Management, Cloudflare) or a shared store such as Redis. MCP reports it as a
JSON-RPC error; a gateway would answer HTTP 429.
"""

import os

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import MiddlewareContext
from fastmcp.server.middleware.rate_limiting import RateLimitError, RateLimitingMiddleware

COSTLY_TOOLS = {"run_analytics_sql", "create_jira_ticket"}
MESSAGE = "Rate limit exceeded for this token: retry in a few seconds."


def token_key(context: MiddlewareContext) -> str:
    """Which bucket a request uses: the token's jti (one budget per token), else its subject."""
    token = get_access_token()
    if token is None:
        return "anonymous"
    claims = token.claims or {}
    return str(claims.get("jti") or claims.get("sub") or token.client_id or "anonymous")


class TokenRateLimit(RateLimitingMiddleware):
    """Every MCP request, per token. Same as FastMCP's, with a message that doesn't echo the token id."""

    async def on_request(self, context, call_next):
        try:
            return await super().on_request(context, call_next)
        except RateLimitError:
            raise RateLimitError(MESSAGE) from None


class CostlyToolRateLimit(RateLimitingMiddleware):
    """A tighter budget, per token, for the costly tools only (one bucket shared by all of them)."""

    async def on_request(self, context, call_next):
        return await call_next(context)  # the general limit covers ordinary requests

    async def on_call_tool(self, context, call_next):
        if context.message.name not in COSTLY_TOOLS:
            return await call_next(context)
        try:
            return await RateLimitingMiddleware.on_request(self, context, call_next)  # the parent's bucket logic
        except RateLimitError:
            raise RateLimitError(f"{MESSAGE} ({context.message.name} has a tighter limit)") from None


def _per_min(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def add_rate_limits(mcp: FastMCP) -> None:
    """Both budgets, read from the environment (per minute, converted to the per-second rate FastMCP uses)."""
    mcp.add_middleware(TokenRateLimit(
        max_requests_per_second=_per_min("MCP_RATE_LIMIT_PER_MIN", 120) / 60,
        burst_capacity=int(_per_min("MCP_RATE_BURST", 30)),
        get_client_id=token_key,
    ))
    mcp.add_middleware(CostlyToolRateLimit(
        max_requests_per_second=_per_min("MCP_COSTLY_RATE_LIMIT_PER_MIN", 20) / 60,
        burst_capacity=int(_per_min("MCP_COSTLY_RATE_BURST", 10)),
        get_client_id=token_key,
    ))
