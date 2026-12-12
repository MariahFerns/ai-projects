r"""Tests the MCP server (mcp_server/server.py) over the same transport real clients use.

Default: stdio, exactly how Claude Desktop, VS Code and the MCP Inspector run it. The test starts
mcp_server\server.py as a CHILD PROCESS and talks MCP over its stdin/stdout. This also checks what only a
real process shows: the file starts on its own (import path, .env), and nothing pollutes stdout (on
stdio, stdout is the protocol channel, so one stray print() breaks every client).

    .venv\Scripts\python scripts\test_mcp_server.py                          stdio (default)
    .venv\Scripts\python scripts\test_mcp_server.py --url http://localhost:8765/mcp --token <token>
                                                       the remote server (the "mcp" container); the token
                                                       comes from scripts\mcp_tokens.py (or env PCI_MCP_TOKEN)
    .venv\Scripts\python scripts\test_mcp_server.py --in-memory               the server object in this process

With --url the security checks run first: /health answers without a token, while /mcp rejects a request
with no token, a forged token (signed with a different key) and an expired token, each with HTTP 401.

The --token given is treated as an AI client's token (scope precheck:read): the sensitive tool
get_assessor_feedback must be invisible and uncallable for it. With --url the test then signs a short-lived
STAFF token itself (needs secrets\mcp\private_key.pem) and checks that the same server offers that tool.
Last, it floods the server with throwaway tokens to check the per-token rate limits.

--in-memory skips the process and the pipe (FastMCP's Client(mcp)): the same MCP messages, faster, handy
while editing tools, but it can't catch start-up or stdout problems. Run the default before relying on it.

Every mode runs the same checks: list tools/resources/prompts, call every tool, schema validation, errors.
Needs Postgres running and the standard + playbook ingested. Exit code 1 if any check fails.
"""

import argparse
import asyncio
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastmcp import Client  # noqa: E402
from fastmcp.client.transports import StdioTransport  # noqa: E402
from fastmcp.exceptions import ResourceError  # noqa: E402

from storage import pg_records as records  # noqa: E402  (only to pick a review with results to query)

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


def text(result) -> str:
    """The text of a tool result (tools returning str send one text block)."""
    return "\n".join(block.text for block in result.content if hasattr(block, "text"))


def http_status(url: str, token: str | None = None) -> int:
    """The HTTP status of a bare MCP request (an initialize call), with or without a bearer token."""
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, body, headers), timeout=60) as response:
            return response.status
    except urllib.error.HTTPError as e:
        return e.code


def forged_tokens() -> dict[str, str]:
    """Tokens the server must reject: right claims but signed with a stranger's key; and expired."""
    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives import serialization

    from mcp_server.server import JWT_AUDIENCE, JWT_ISSUER, READ_SCOPE
    now = int(time.time())
    claims = {"sub": "test", "iss": JWT_ISSUER, "aud": JWT_AUDIENCE, "scope": READ_SCOPE, "iat": now, "exp": now + 600}
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    tokens = {"forged signature": jwt.encode(claims, stranger, algorithm="RS256")}
    real_key = ROOT / "secrets" / "mcp" / "private_key.pem"
    if real_key.exists():  # the right key but already expired
        tokens["expired"] = jwt.encode({**claims, "iat": now - 7200, "exp": now - 3600}, real_key.read_bytes(),
                                       algorithm="RS256")
    return tokens


GATED = {"get_assessor_feedback", "create_jira_ticket", "run_analytics_sql", "search_insights"}  # each needs one more scope
GATE_SCOPE = {"get_assessor_feedback": "precheck:feedback", "create_jira_ticket": "precheck:write",
              "run_analytics_sql": "precheck:analytics", "search_insights": "precheck:analytics"}


def unlocked_tools(args) -> set[str]:
    """The gated tools this run's token should see: none on stdio / in memory (not registered); over HTTP,
    those whose scope the token carries (read from the token itself, e.g. an agent token with analytics)."""
    if not (args.url and args.token):
        return set()
    import jwt
    scopes = set(jwt.decode(args.token, options={"verify_signature": False}).get("scope", "").split())
    return {tool for tool, scope in GATE_SCOPE.items() if scope in scopes}


def signed_token(subject: str, scopes: list[str], clients: list[str] | None = None) -> str | None:
    """A 10-minute token signed with the real key (None if the key isn't here). A fresh jti every time, so
    it gets its own rate-limit budget and never shares one with another run or another check.
    clients: the clients claim (whose reviews analytics shows; None = no claim at all)."""
    import uuid

    import jwt

    from mcp_server.common import JWT_AUDIENCE, JWT_ISSUER
    real_key = ROOT / "secrets" / "mcp" / "private_key.pem"
    if not real_key.exists():
        return None
    now = int(time.time())
    claims = {"sub": subject, "iss": JWT_ISSUER, "aud": JWT_AUDIENCE, "scope": " ".join(scopes),
              "iat": now, "exp": now + 600, "jti": str(uuid.uuid4())}
    if clients is not None:
        claims["clients"] = clients
    return jwt.encode(claims, real_key.read_bytes(), algorithm="RS256")


def staff_token(clients: list[str] | None = ("*",)) -> str | None:
    """A token with EVERY scope. Stands in for a staff tool: the only kind of client that may read feedback
    or create tickets. All clients by default; clients=None leaves the claim out."""
    from mcp_server.common import SCOPES
    return signed_token("test-staff", list(SCOPES.values()), None if clients is None else list(clients))


async def staff_checks(url: str) -> None:
    """The same server with a staff token: the three gated tools appear and work."""
    token = staff_token()
    if not token:
        print(r"SKIP  staff-token checks (no secrets\mcp\private_key.pem to sign one)")
        return
    async with Client(url, auth=token) as client:
        tools = {t.name: t for t in await client.list_tools()}
        check("staff token: 10 tools incl. the 4 gated ones", len(tools) == 10 and GATED <= set(tools),
              ", ".join(sorted(GATED & set(tools))))
        jira_tool = tools.get("create_jira_ticket")
        check("create_jira_ticket marked as a write (not read-only, idempotent)",
              bool(jira_tool and not jira_tool.annotations.read_only_hint and jira_tool.annotations.idempotent_hint))
        resources = {str(r.uri) for r in await client.list_resources()}
        check("staff token: analytics schema resource listed", "precheck://analytics/schema" in resources)

        # Assessor feedback
        rows = records._execute("SELECT thread_id FROM feedback ORDER BY id DESC LIMIT 1")
        if rows:
            out = text(await client.call_tool("get_assessor_feedback", {"thread_id": rows[0]["thread_id"]}))
            check("staff token: feedback returned", out.startswith("- ") and ("👍" in out or "👎" in out),
                  out.splitlines()[0][:70])
        else:
            check("a review with assessor feedback exists", False)

        # Analytics: rows back for a SELECT on the views; writes and real tables refused with the reason
        result = (await client.call_tool("run_analytics_sql", {
            "sql": "SELECT final_verdict, count(*) AS n FROM analytics.check_results GROUP BY 1"})).structured_content
        check("run_analytics_sql returns rows", bool(result and result["rows"]), str(result and result["rows"])[:60])
        for name, query in {"DELETE": "DELETE FROM runs", "a real table": "SELECT * FROM feedback"}.items():
            try:
                await client.call_tool("run_analytics_sql", {"sql": query})
                check(f"run_analytics_sql refuses {name}", False, "it ran")
            except Exception as e:  # noqa: BLE001  (ToolError with the reason)
                check(f"run_analytics_sql refuses {name}", "allowed" in str(e), str(e)[:60])

        # Saved insights: save a test one here (table + embedding), find it through the server, then remove it
        from agent import analytics
        report = {"headline": "Test insight about zebra-striped quarterly widgets", "caveats": [],
                  "findings": [{"statement": "Widgets failed 3 times.", "verified": True, "unchecked": []},
                               {"statement": "An invented 99 here.", "verified": False, "unchecked": ["99"]}]}
        insight_id = analytics.save_insight({"question": "How did the zebra-striped quarterly widgets do?",
                                             "sql": "SELECT 1", "columns": ["n"], "rows": [[3]]}, report,
                                            scope=analytics.ALL_CLIENTS)
        try:
            out = text(await client.call_tool("search_insights", {"query": "zebra-striped quarterly widgets"}))
            check("search_insights finds a saved insight, verified findings only",
                  "zebra-striped" in out and "failed 3 times" in out and "invented" not in out, out.splitlines()[0][:70])
        finally:
            analytics.delete_insight(insight_id, scope=analytics.ALL_CLIENTS)

    # Row-level security through the server: a token without a clients claim sees no client's reviews
    count = "SELECT count(*) AS n FROM analytics.reviews WHERE client_id IS NOT NULL OR source = 'app'"
    async with Client(url, auth=staff_token(clients=None)) as client:
        rows = (await client.call_tool("run_analytics_sql", {"sql": count})).structured_content["rows"]
        check("a token without a clients claim: 0 reviews (row-level security)", rows == [[0]], str(rows))

        # Jira: refused for an analysis that isn't approved; for an approved one, a ticket (or a dry run)
        pending = records._execute("SELECT id FROM thumbs_down_analyses WHERE status <> 'approved' LIMIT 1")
        if pending:
            try:
                await client.call_tool("create_jira_ticket", {"analysis_id": pending[0]["id"]})
                check("create_jira_ticket refuses an unapproved fix", False, "it ran")
            except Exception as e:  # noqa: BLE001
                check("create_jira_ticket refuses an unapproved fix", "only approved" in str(e), str(e)[:60])
        approved = records._execute("SELECT id FROM thumbs_down_analyses WHERE status = 'approved' "
                                    "AND fix_type <> 'no_action' ORDER BY id LIMIT 1")
        if approved:
            first = (await client.call_tool("create_jira_ticket", {"analysis_id": approved[0]["id"]})).structured_content
            again = (await client.call_tool("create_jira_ticket", {"analysis_id": approved[0]["id"]})).structured_content
            if first["status"] == "dry_run":
                check("create_jira_ticket dry run (no Jira settings)", first["summary"].startswith("[PCI precheck]"),
                      first["summary"][:60])
            else:
                check("create_jira_ticket is idempotent (same key twice)",
                      again["status"] == "exists" and again["key"] == first["key"], f"{first['key']}: {again['status']}")
        else:
            print("SKIP  create_jira_ticket on an approved fix (approve one on the thumbs-down page first)")


async def rate_limit_checks(url: str) -> None:
    """Per-token rate limits (mcp_server/rate_limit.py): a token that floods the server is stopped, another
    token is not, and the costly tools run out long before the general budget does."""
    from mcp_server.common import ANALYTICS_SCOPE, READ_SCOPE
    flooder, bystander = signed_token("test-flood", [READ_SCOPE]), signed_token("test-bystander", [READ_SCOPE])
    if not flooder:
        print(r"SKIP  rate-limit checks (no secrets\mcp\private_key.pem to sign tokens)")
        return

    async def calls_until_limited(token: str, call, max_calls: int) -> int | None:
        """How many calls succeed before the server says "Rate limit" (None = never limited)."""
        async with Client(url, auth=token) as client:
            for n in range(max_calls):
                try:
                    await call(client)
                except Exception as e:  # noqa: BLE001
                    if "Rate limit" in str(e):
                        return n
                    raise
        return None

    n = await calls_until_limited(flooder, lambda c: c.list_tools(), 300)
    check("a flooding token is rate-limited", n is not None, f"after {n} requests")
    async with Client(url, auth=bystander) as client:  # straight away: its own, untouched budget
        check("another token is not affected (limit is per token)", len(await client.list_tools()) >= 6)

    analyst = signed_token("test-analyst", [READ_SCOPE, ANALYTICS_SCOPE])
    query = {"sql": "SELECT count(*) AS n FROM analytics.reviews"}
    n = await calls_until_limited(analyst, lambda c: c.call_tool("run_analytics_sql", query), 60)
    check("costly tool (run_analytics_sql) has a tighter limit", n is not None and n < 25, f"after {n} calls")


def security_checks(url: str) -> None:
    """The remote server's front door: health is open, everything else needs a valid token."""
    health = url.rsplit("/mcp", 1)[0] + "/health"
    with urllib.request.urlopen(health, timeout=30) as response:
        check("/health answers without a token", response.status == 200, health)
    check("no token -> 401", http_status(url) == 401)
    for name, token in forged_tokens().items():
        check(f"{name} token -> 401", http_status(url, token) == 401)


def make_client(args) -> Client:
    """A FastMCP client over the chosen transport. The checks below don't change with the transport."""
    if args.url:
        # Streamable HTTP: the server must already be running. auth=<token> sends "Authorization: Bearer ..."
        return Client(args.url, auth=args.token)
    if args.in_memory:
        from mcp_server.server import mcp  # imported only here, so stdio mode never loads it in this process
        return Client(mcp)
    # stdio: the same command a client config holds. sys.executable = this venv's python.
    # cwd=ROOT mirrors a client starting it; the server doesn't depend on cwd (it fixes its own import path
    # and config.py loads .env from the project folder), so any cwd would work.
    return Client(StdioTransport(command=sys.executable, args=[str(ROOT / "mcp_server" / "server.py")], cwd=str(ROOT)))


async def main(args) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # the details include emoji; a Windows console defaults to cp1252
    mode = args.url or ("in-memory" if args.in_memory else "stdio (child process)")
    print(f"Transport: {mode}\n")
    if args.url:
        security_checks(args.url)
    async with make_client(args) as client:  # connect + MCP initialize handshake
        check("server identifies as pci-precheck", client.initialize_result is None
              or client.initialize_result.server_info.name == "pci-precheck")
        tools = {t.name: t for t in await client.list_tools()}
        unlocked = unlocked_tools(args)  # gated tools this token's scopes allow (none for a plain read token)
        check(f"{6 + len(unlocked)} tools listed", len(tools) == 6 + len(unlocked), ", ".join(sorted(tools)))
        check("all tools read-only (except the write tool)", all(
            t.annotations and t.annotations.read_only_hint for name, t in tools.items() if name != "create_jira_ticket"))
        # Gated tools: not registered without auth (stdio, in-memory); hidden from a token without their scope
        hidden = GATED - unlocked
        check(f"gated tools without this token's scope not offered ({', '.join(sorted(hidden))})",
              not hidden & set(tools) and unlocked <= set(tools))
        if "get_assessor_feedback" in hidden:
            try:
                await client.call_tool("get_assessor_feedback", {"thread_id": "abc"})
                check("calling get_assessor_feedback anyway fails", False)
            except Exception as e:  # noqa: BLE001  (ToolError: unknown tool)
                check("calling get_assessor_feedback anyway fails", True, str(e)[:60])
        resources = await client.list_resources()
        templates = await client.list_resource_templates()
        prompts = await client.list_prompts()
        n_resources = 1 + ("run_analytics_sql" in unlocked)  # + the analytics schema resource
        check(f"{n_resources} resource(s) + 1 template + 1 prompt",
              (len(resources), len(templates), len(prompts)) == (n_resources, 1, 1),
              f"{[str(r.uri) for r in resources]} {[t.uri_template for t in templates]} {[p.name for p in prompts]}")

        out = text(await client.call_tool("search_pci_standard", {"query": "incident response plan", "requirement": "12.10"}))
        check("search_pci_standard 12.10", "12.10" in out, out.splitlines()[0][:70])

        out = text(await client.call_tool("search_remediation_playbook", {"query": "annual review", "precheck_id": "ISP-02"}))
        check("search_remediation_playbook ISP-02", "ISP-02" in out, out[:70].replace("\n", " "))

        out = text(await client.call_tool("search_remediation_playbook",
                                          {"query": "related documents outrank", "section": "failure_patterns"}))
        check("playbook failure_patterns", out != "Nothing found.", out[:70].replace("\n", " "))

        reviews = (await client.call_tool("list_reviews", {"limit": 5})).structured_content["result"]
        check("list_reviews (structured)", isinstance(reviews, list), f"{len(reviews)} reviews")
        # The review tools need a review with results and stored chunks: the newest one from any source
        # (app, run_samples, test), since list_reviews only shows app runs and the newest may be unfinished
        rows = records._execute("SELECT thread_id FROM runs WHERE jsonb_array_length(results) > 0 ORDER BY created_at DESC LIMIT 1")
        if rows:
            thread_id = rows[0]["thread_id"]
            out = text(await client.call_tool("get_review_results", {"thread_id": thread_id}))
            check("get_review_results", out.startswith("File(s):"), out.splitlines()[0][:70])
            out = text(await client.call_tool("get_review_results", {"thread_id": thread_id,
                                                                     "precheck_id": "GEN-APPROVAL"}))
            check("get_review_results one check", "GEN-APPROVAL" in out, out.splitlines()[-1][:70])
            check("no assessor ratings in get_review_results", "Assessor:" not in out)
            out = text(await client.call_tool("search_review_documents", {"thread_id": thread_id, "query": "approved by"}))
            check("search_review_documents", out.startswith("[1]"), out.splitlines()[0][:70])
            # Words taken from the passage just found by meaning must also be found as plain text
            words = " ".join([w for w in re.findall(r"[A-Za-z]{6,}", out.split("\n", 1)[-1])][:2])
            out = text(await client.call_tool("find_text_in_review_documents", {"thread_id": thread_id, "text": words}))
            check(f"find_text_in_review_documents finds '{words}'", out.startswith("[1]"), out.splitlines()[0][:70])
            out = text(await client.call_tool("find_text_in_review_documents",
                                              {"thread_id": thread_id, "text": "zebra quokka marmalade"}))
            check("find_text_in_review_documents: absent words not found", out.startswith("Not found"), out[:70])
        else:
            check("a review with results exists (run scripts\\run_samples.py first)", False)
        out = text(await client.call_tool("get_review_results", {"thread_id": "no-such-review"}))
        check("unknown review handled", out.startswith("No review"), out)

        # Invalid arguments are rejected by the schema before the tool runs (k must be 1..10)
        try:
            await client.call_tool("search_pci_standard", {"query": "x", "k": 50})
            check("schema rejects k=50", False)
        except Exception as e:  # ToolError from the client
            check("schema rejects k=50", True, type(e).__name__)

        data = json.loads((await client.read_resource("precheck://catalog"))[0].text)
        from components import catalog  # the count follows the catalog (it grew from 7 to 10 with the table types)
        expected = len(catalog.load_catalog()["document_types"])
        check("catalog resource", len(data["document_types"]) == expected,
              f"{len(data['document_types'])} document types, catalog has {expected}")
        fw = next((t for t in data["document_types"] if t["id"] == "firewall_ruleset"), {})
        check("catalog: a firewall rule export runs only the date common check", fw.get("common_checks") == ["GEN-DATE"],
              str(fw.get("common_checks")))
        check_def = json.loads((await client.read_resource("precheck://checks/IRP-01"))[0].text)
        check("check template IRP-01", check_def["id"] == "IRP-01", check_def["title"])
        try:
            await client.read_resource("precheck://checks/NOPE-99")
            check("unknown check -> error", False)
        except (ResourceError, Exception) as e:
            check("unknown check -> error", True, type(e).__name__)

        prompt = await client.get_prompt("explain_review", {"thread_id": "abc", "audience": "client"})
        check("explain_review prompt", "get_review_results" in prompt.messages[0].content.text)

    if args.url:  # same server, different caller: what a staff token unlocks
        await staff_checks(args.url)
        await rate_limit_checks(args.url)  # last: it deliberately exhausts its own tokens' budgets

    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Test the MCP server over stdio (default), HTTP or in memory")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--url", help="test a running HTTP server, e.g. http://localhost:8765/mcp")
    transport.add_argument("--in-memory", action="store_true", help="no process: the server object in this process")
    parser.add_argument("--token", default=os.getenv("PCI_MCP_TOKEN") or os.getenv("MCP_TOKEN"),
                        help="access token for --url (scripts/mcp_tokens.py issue ...); default: env PCI_MCP_TOKEN")
    asyncio.run(main(parser.parse_args()))
