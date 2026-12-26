"""Per-token rate limits for the remote MCP server (HTTP only; added by server.py when auth is on).

Why: tokens decide WHO may call, not HOW OFTEN. A leaked token or a client agent stuck in a loop could
otherwise hammer the server (Postgres, the embedding model, Jira).

How: a token bucket per token. Each caller has a bucket of `burst` requests that refills at a steady rate; a
request with an empty bucket gets an MCP error instead of running. The caller is the token's unique id (jti),
so every token has its own budget and one runaway caller can't starve the others. (Key on "sub" instead to
budget per user across all their tokens.)

Two budgets, both per token:
    every MCP request      MCP_RATE_LIMIT_PER_MIN (default 120), burst MCP_RATE_BURST (30)
    the costly tools       MCP_COSTLY_RATE_LIMIT_PER_MIN (20), burst MCP_COSTLY_RATE_BURST (10), shared by
                           run_analytics_sql (real SQL) and create_jira_ticket (an outside API)

Where the buckets live:
    REDIS_URL set (Docker Compose, Kubernetes)   in Redis, so every replica shares one budget per token.
        With the buckets in each process's memory, 3 replicas behind a load balancer would give a token 3
        times its limit. The bucket is updated by one Lua script, which Redis runs atomically, so two replicas
        can't both take the last request; it uses Redis's clock, so replicas with drifting clocks agree.
    no REDIS_URL (local runs, the in-memory tests)   in this process's memory, as before.
If Redis can't be reached the request is ALLOWED (fail open) and a warning is logged, at most once a minute:
the limit protects cost and capacity, while access control is the token check, which never fails open.
MCP reports a rate limit as a JSON-RPC error; a gateway in front would answer HTTP 429 instead.
"""

import logging
import os
import time

from fastmcp import FastMCP
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.server.middleware.rate_limiting import RateLimitError, TokenBucketRateLimiter

log = logging.getLogger(__name__)

COSTLY_TOOLS = {"run_analytics_sql", "create_jira_ticket"}
MESSAGE = "Rate limit exceeded for this token: retry in a few seconds."
KEY_PREFIX = "mcp:rl"

# KEYS[1] = the bucket, ARGV = capacity, refill rate per second. Returns 1 (allowed) or 0.
# The bucket is a hash {tokens, ts}; it expires once it would have refilled completely (plus a minute).
_TOKEN_BUCKET = """
local t = redis.call('TIME')
local now = tonumber(t[1]) + tonumber(t[2]) / 1000000
local capacity = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local state = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local tokens = tonumber(state[1])
local ts = tonumber(state[2])
if tokens == nil or ts == nil then
    tokens = capacity
    ts = now
end
tokens = math.min(capacity, tokens + math.max(0, now - ts) * rate)
local allowed = 0
if tokens >= 1 then
    tokens = tokens - 1
    allowed = 1
end
redis.call('HSET', KEYS[1], 'tokens', tostring(tokens), 'ts', tostring(now))
redis.call('EXPIRE', KEYS[1], math.ceil(capacity / rate) + 60)
return allowed
"""


class Budget:
    """One budget (a name, a rate and a burst) with a token bucket per caller: in Redis or in memory."""

    def __init__(self, name: str, per_minute: float, burst: int, redis_url: str | None = None):
        self.name, self.rate, self.burst = name, per_minute / 60, burst
        self._memory: dict[str, TokenBucketRateLimiter] = {}  # one per token; tokens are few (issued by us)
        self._redis = self._script = None
        self._warned_at = 0.0
        if redis_url:
            from redis.asyncio import Redis
            # Short timeouts: a slow Redis must not slow every MCP request down
            self._redis = Redis.from_url(redis_url, socket_timeout=0.5, socket_connect_timeout=0.5)
            self._script = self._redis.register_script(_TOKEN_BUCKET)

    @property
    def shared(self) -> bool:
        return self._redis is not None

    async def aclose(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()

    async def allow(self, caller: str) -> bool:
        if self._script is not None:
            try:
                return bool(await self._script(keys=[f"{KEY_PREFIX}:{self.name}:{caller}"], args=[self.burst, self.rate]))
            except Exception as e:  # noqa: BLE001  (Redis down or slow: fail open, see the module docstring)
                if time.monotonic() - self._warned_at > 60:
                    self._warned_at = time.monotonic()
                    log.warning("MCP rate limit %s: Redis unreachable, requests are not limited (%s)",
                                self.name, type(e).__name__)
                return True
        bucket = self._memory.get(caller)
        if bucket is None:
            bucket = self._memory[caller] = TokenBucketRateLimiter(self.burst, self.rate)
        return await bucket.consume()


def token_key(context: MiddlewareContext) -> str:
    """Which bucket a request uses: the token's jti (one budget per token), else its subject."""
    token = get_access_token()
    if token is None:
        return "anonymous"
    claims = token.claims or {}
    return str(claims.get("jti") or claims.get("sub") or token.client_id or "anonymous")


class TokenRateLimit(Middleware):
    """Every MCP request, per token. The message doesn't echo the token id."""

    def __init__(self, budget: Budget):
        self.budget = budget

    async def on_request(self, context, call_next):
        if not await self.budget.allow(token_key(context)):
            raise RateLimitError(MESSAGE)
        return await call_next(context)


class CostlyToolRateLimit(Middleware):
    """A tighter budget, per token, for the costly tools only (one bucket shared by all of them)."""

    def __init__(self, budget: Budget):
        self.budget = budget

    async def on_call_tool(self, context, call_next):
        if context.message.name in COSTLY_TOOLS and not await self.budget.allow(token_key(context)):
            raise RateLimitError(f"{MESSAGE} ({context.message.name} has a tighter limit)")
        return await call_next(context)


def _per_min(name: str, default: float) -> float:
    return float(os.getenv(name, default))


def budgets(redis_url: str | None = None) -> tuple[Budget, Budget]:
    """The two budgets, read from the environment (per minute)."""
    return (Budget("requests", _per_min("MCP_RATE_LIMIT_PER_MIN", 120), int(_per_min("MCP_RATE_BURST", 30)), redis_url),
            Budget("costly", _per_min("MCP_COSTLY_RATE_LIMIT_PER_MIN", 20), int(_per_min("MCP_COSTLY_RATE_BURST", 10)),
                   redis_url))


def add_rate_limits(mcp: FastMCP) -> None:
    redis_url = os.getenv("REDIS_URL") or None
    general, costly = budgets(redis_url)
    mcp.add_middleware(TokenRateLimit(general))
    mcp.add_middleware(CostlyToolRateLimit(costly))
    log.info("MCP rate limits: %s", "shared in Redis" if redis_url else "in this process's memory")
