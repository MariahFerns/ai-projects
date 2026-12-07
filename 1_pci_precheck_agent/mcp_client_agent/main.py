r"""Command-line chat with the MCP-client agent (mcp_agent.py).

Setup once (its own venv, see requirements.txt):
    py -3.12 -m venv mcp_client_agent\.venv
    mcp_client_agent\.venv\Scripts\python -m pip install -r mcp_client_agent\requirements.txt
Needs the PCI MCP server running (docker compose --profile mcp up -d) and, in .env:
    PCI_MCP_TOKEN   a token from scripts\mcp_tokens.py issue my-agent --scope analytics
    JIRA_*          optional: adds Jira's MCP server (read-only)
Run:
    mcp_client_agent\.venv\Scripts\python mcp_client_agent\main.py
    mcp_client_agent\.venv\Scripts\python mcp_client_agent\main.py --ask "Which checks fail most often?"
"""

import argparse
import asyncio
import sys

from langchain_core.messages import ToolMessage

from mcp_agent import MCP_CONFIG, build_agent

THREAD = {"configurable": {"thread_id": "cli"}}  # one conversation per run


async def ask(agent, text: str) -> None:
    before = len((await agent.aget_state(THREAD)).values.get("messages", []))
    result = await agent.ainvoke({"messages": [{"role": "user", "content": text}]}, THREAD)
    used = [m.name for m in result["messages"][before:] if isinstance(m, ToolMessage)]
    if used:
        print(f"  [tools over MCP: {', '.join(used)}]")
    print(f"agent> {result['messages'][-1].content}\n")


async def main(args) -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # answers contain characters a Windows console can't print
    try:
        agent, tools = await build_agent()
    except Exception as e:  # noqa: BLE001  (connecting is what usually fails: say what to check)
        print(f"Could not load the MCP tools: {type(e).__name__}: {e}")
        print(f"- Servers come from {MCP_CONFIG}")
        print("- Is the PCI server running?  docker compose --profile mcp up -d")
        print("- Is PCI_MCP_TOKEN in .env, and still valid?")
        return
    print(f"{len(tools)} tools from MCP: {', '.join(t.name for t in tools)}\n")
    if args.ask:
        for question in args.ask:
            print(f"you> {question}")
            await ask(agent, question)
        return
    print("Type 'exit' to quit.")
    while True:
        try:
            text = input("you> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in {"exit", "quit"}:
            break
        if text:
            await ask(agent, text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="An LLM agent whose tools all come from MCP servers")
    parser.add_argument("--ask", action="append", help="ask this and exit (repeatable: one conversation)")
    asyncio.run(main(parser.parse_args()))
