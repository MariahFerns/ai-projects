"""An LLM agent that gets ALL its tools over MCP: the PCI precheck server, plus Jira's MCP server.

This is the consumer side of MCP, the counterpart to mcp_server/. It imports nothing from this project: it
knows only what's in the project's .mcp.json (server URLs and how to authenticate) and what the servers
offer when it connects. Any team's agent, in any language, could do the same.

The flow:
    .mcp.json --mcp_servers()--> MultiServerMCPClient --get_tools()--> LangChain tools
    tools + ChatGroq + system prompt + memory --create_agent()--> agent

What it can do is decided by the servers, not by this code: the PCI server shows each tool only to tokens
with the right scope. With a plain read token there's no run_analytics_sql; with --scope analytics there is.
The review chat in the app (agent/chat.py) does NOT work this way, on purpose: it runs in the same process
as the data, so it calls the lookups directly (no network, no token) and may show assessor ratings.
"""

import json
import os
import re
import shutil
import sys
from datetime import date
from pathlib import Path

from dotenv import load_dotenv
from langchain.agents import create_agent
from langchain_groq import ChatGroq
from langchain_mcp_adapters.client import MultiServerMCPClient
from langgraph.checkpoint.memory import InMemorySaver

PROJECT = Path(__file__).resolve().parents[1]
MCP_CONFIG = PROJECT / ".mcp.json"  # the same file Claude Code reads: one source of truth for both clients
load_dotenv(PROJECT / ".env")  # GROQ_API_KEY, PCI_MCP_TOKEN, JIRA_* (variables already set win)

LLM_MODEL = "openai/gpt-oss-120b"  # the project's model on Groq
SYSTEM_PROMPT = f"""You are an assistant for a PCI DSS evidence precheck team. Today is {date.today().isoformat()}.
Answer only from the tools; cite sources in plain words, e.g. (PCI DSS 12.10.1) or (Jira PCI-12).
- Reviews and verdicts: list_reviews, get_review_results, search_review_documents (by meaning),
  find_text_in_review_documents (exact words: is it in the documents at all?).
- The standard and how to fix gaps: search_pci_standard, search_remediation_playbook.
- Counts, trends, "which checks fail most": run_analytics_sql, if you have it. Write one PostgreSQL SELECT over
  the views described below; if it's refused, read the reason and fix the query.
- What the team found before ("what do we know about incident response plans?"): search_insights, if you
  have it. Its findings are dated: say the date, and use run_analytics_sql for today's numbers.
- Jira (read-only): jira_search with JQL, e.g. project = PCI AND text ~ "ISP-02", and jira_get_issue.
Keep answers short."""


def expand(value: str) -> str:
    """${VAR} -> its value from the environment (as Claude Code does with .mcp.json). Missing -> ''."""
    return re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), ""), value)


def resolve_command(command: str) -> str:
    """The program to start for a stdio server. On Windows, prefer the .exe: Docker's folder also holds an
    extensionless 'docker' shell script, which Python's PATH lookup can pick and Windows can't run."""
    if sys.platform == "win32":
        return shutil.which(command + ".exe") or shutil.which(command) or command
    return command


def mcp_servers() -> dict:
    """The servers in .mcp.json, in MultiServerMCPClient's format. A server whose settings use an empty
    variable (no token yet, no Jira site) is skipped, so the others still work."""
    servers = {}
    for name, s in json.loads(MCP_CONFIG.read_text(encoding="utf-8"))["mcpServers"].items():
        raw = json.dumps(s)
        missing = [v for v in re.findall(r"\$\{(\w+)\}", raw) if not os.getenv(v)]
        if missing:
            print(f"  [skipping '{name}': {', '.join(sorted(set(missing)))} not set]")
            continue
        if s["type"] == "http":  # .mcp.json says "http"; the adapter calls it "streamable_http"
            servers[name] = {"transport": "streamable_http", "url": expand(s["url"]),
                             "headers": {k: expand(v) for k, v in s.get("headers", {}).items()}}
        elif s["type"] == "stdio":  # the adapter starts it as a child process (here: a Docker container)
            servers[name] = {"transport": "stdio", "command": resolve_command(s["command"]), "args": [expand(a) for a in s["args"]],
                             "env": {k: expand(v) for k, v in s.get("env", {}).items()}}
    return servers


async def build_agent():
    """Returns (agent, tools). Connects to every server, turns their tools into LangChain tools, and adds the
    analytics schema (an MCP RESOURCE) to the prompt when this token may use analytics."""
    client = MultiServerMCPClient(mcp_servers())
    tools = await client.get_tools()
    prompt = SYSTEM_PROMPT
    if any(t.name == "run_analytics_sql" for t in tools):
        blobs = await client.get_resources("pci-precheck", uris=["precheck://analytics/schema"])
        prompt += "\n\n" + blobs[0].as_string()
    llm = ChatGroq(model=LLM_MODEL, temperature=0, max_tokens=2000)
    # create_agent runs the loop: LLM -> tool call (over MCP) -> result -> LLM -> ... -> answer.
    # InMemorySaver keeps the conversation per thread_id until the program ends.
    return create_agent(model=llm, tools=tools, system_prompt=prompt, checkpointer=InMemorySaver()), tools
