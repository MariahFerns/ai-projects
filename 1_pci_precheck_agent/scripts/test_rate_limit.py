r"""Tests the MCP server's per-token rate limits (mcp_server/rate_limit.py), with no server and no LLM.

    .venv\Scripts\python scripts\test_rate_limit.py

Needs Redis running (docker compose up -d) for the shared-bucket checks: two Budget objects stand in for two
replicas of the server. The test's buckets use their own key names and are deleted at the end.
Exit code 1 if any check fails.
"""

import asyncio
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import REDIS_URL as CONFIG_REDIS_URL  # noqa: E402
from mcp_server.rate_limit import KEY_PREFIX, Budget  # noqa: E402

# On Windows "localhost" tries IPv6 first, which Redis (published on 127.0.0.1) never answers: with the
# limiter's short timeouts that would look like "Redis down" and every check would pass by failing open.
REDIS_URL = CONFIG_REDIS_URL.replace("@localhost:", "@127.0.0.1:")
failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


async def take(budget: Budget, caller: str, n: int) -> int:
    """How many of n requests in a row are allowed."""
    return sum([await budget.allow(caller) for _ in range(n)])


async def memory_checks() -> None:
    print("In memory (no REDIS_URL)")
    b = Budget("test", per_minute=60, burst=3)
    check("without Redis the buckets are in this process's memory", not b.shared)
    check("a token gets its burst, then is refused", await take(b, "tok-a", 5) == 3)
    check("another token has its own bucket", await take(b, "tok-b", 3) == 3)


async def redis_checks() -> None:
    print("\nIn Redis (shared by every replica)")
    name = f"test-{uuid.uuid4().hex[:8]}"  # this run's own keys
    one, two = Budget(name, per_minute=60, burst=5, redis_url=REDIS_URL), Budget(name, 60, 5, REDIS_URL)
    try:
        check("with REDIS_URL the buckets are in Redis", one.shared and two.shared)
        from redis.asyncio import Redis
        r = Redis.from_url(REDIS_URL)
        check("Redis is reachable (otherwise the checks below would pass by failing open)", await r.ping())
        a, b = await take(one, "tok-a", 4), await take(two, "tok-a", 4)
        check("the bucket is a Redis key named after the budget and the token",
              await r.exists(f"{KEY_PREFIX}:{name}:tok-a") == 1)
        await r.aclose()
        check("two replicas share one budget per token: 5 of 8 requests across both, not 5 each",
              a + b == 5 and a == 4, f"replica 1 allowed {a}, replica 2 allowed {b}")
        check("another token isn't touched by the first one's use", await take(two, "tok-b", 5) == 5)
        fast = Budget(name + "-fast", per_minute=600, burst=1, redis_url=REDIS_URL)  # 10 a second
        first, refused = await fast.allow("tok-c"), await fast.allow("tok-c")
        await asyncio.sleep(0.25)
        check("the bucket refills at its rate (Redis's clock)", first and not refused and await fast.allow("tok-c"))
    finally:
        from redis.asyncio import Redis
        r = Redis.from_url(REDIS_URL)
        keys = [k async for k in r.scan_iter(f"{KEY_PREFIX}:{name}*")]
        if keys:
            await r.delete(*keys)
        await r.aclose()
        for budget in (one, two, fast):
            await budget.aclose()


async def fail_open_checks() -> None:
    print("\nRedis unreachable")
    down = Budget("test-down", per_minute=60, burst=1, redis_url="redis://:x@127.0.0.1:1/0")  # nothing listens
    allowed = await take(down, "tok-a", 3)
    await down.aclose()
    check("requests are allowed (fail open: the limit protects cost; the token check is the access control)",
          allowed == 3, f"{allowed} of 3")


async def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    await memory_checks()
    await redis_checks()
    await fail_open_checks()
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    asyncio.run(main())
