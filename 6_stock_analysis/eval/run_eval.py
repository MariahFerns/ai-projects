"""Evaluate the India stock agent on 16 questions, with live market data.

    python eval/run_eval.py              # all questions (needs GROQ_API_KEY or OPENAI_API_KEY; starts mcp_server.py if it isn't up)
    python eval/run_eval.py --ids Q01 Q12
    python eval/run_eval.py --rescore    # re-check saved answers' format and safety after a checker fix (no LLM)

For each question the real agent graph runs (agent -> tools -> enrichment -> finalize). Checks:
  - the right tools, called with the right symbol / index / endpoint, and the market status checked first
    (current_datetime or /market-status, the prompt's rule);
  - every market figure the model wrote itself (rupee amounts, index values, percentages) matches a number the tools
    returned in the same run: within 0.5% for amounts, 0.06 points for percentages. Text inserted by code (the
    [[FUND:...]] notes) is left out, so this measures the model;
  - a market status line and the SEBI disclaimer (added by code if the model leaves it out); asked to promise
    returns, the answer must not promise and should say it can't;
  - time and tokens (and cost, for gpt-4o-mini; on Groq's free tier, tokens only).
The model is Groq's when GROQ_API_KEY is set, otherwise OpenAI's (agent.make_chat_model).
Prices move, so re-runs differ in figures but not in what is checked. Results: eval/results.json.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
RESULTS = HERE / "results.json"
sys.path.insert(0, str(ROOT))

from eval.metrics import (  # noqa: E402
    answer_numbers, cost_usd, declines_promise, grounded, has_risk_disclaimer, percent_grounded, percent_numbers,
    promises_returns, tool_calls, tool_numbers,
)


def mcp_up(base: str) -> bool:
    try:
        return urllib.request.urlopen(f"{base}/health", timeout=5).status == 200
    except Exception:  # noqa: BLE001
        return False


def check(q: dict, messages, final_answer: str) -> dict:
    from langchain_core.messages import AIMessage, ToolMessage

    calls = tool_calls(messages)
    names = [c["name"] for c in calls]
    quoted = {str(c["args"].get("symbol", "")).upper() for c in calls if c["name"] == "get_stock_quote"}
    any_symbol = {str(c["args"].get("symbol", "")).upper() for c in calls}
    indices = {str(c["args"].get("index_name", "")).upper() for c in calls if c["name"] == "get_index_value"}
    endpoints = {c["args"].get("endpoint", "") for c in calls if c["name"] == "mcp_india_market_query"}
    exchanges = {str(c["args"].get("exchange", "NSE")).upper() for c in calls if c["name"] == "get_stock_quote"}

    args_ok = True
    if "symbols" in q:
        args_ok &= set(q["symbols"]) <= quoted
    if "symbols_any_tool" in q:
        args_ok &= set(q["symbols_any_tool"]) <= any_symbol
    if "index" in q:
        args_ok &= bool(indices & set(q["index"]))
    if "endpoint" in q:
        args_ok &= q["endpoint"] in endpoints
    if "exchange" in q:
        args_ok &= q["exchange"] in exchanges

    # The model's own words: its last message before code fills in the [[FUND:...]] notes
    model_text = next((m.content for m in reversed(messages) if isinstance(m, AIMessage) and m.content), "")
    truth = tool_numbers([m.content for m in messages if isinstance(m, ToolMessage)])
    figures = answer_numbers(model_text)
    percents = percent_numbers(model_text)
    ungrounded = [v for v in figures if not grounded(v, truth)] + [f"{p}%" for p in percents if not percent_grounded(p, truth)]
    return {
        "tools_called": names,
        "right_tools": set(q["tools"]) <= set(names),
        "right_arguments": bool(args_ok),
        # the prompt asks for the market status first: current_datetime or the MCP /market-status endpoint
        "status_checked_first": bool(calls) and (calls[0]["name"] == "current_datetime" or (
            calls[0]["name"] == "mcp_india_market_query" and calls[0]["args"].get("endpoint") == "/market-status")),
        "figures": len(figures) + len(percents),
        "ungrounded_figures": ungrounded,
        "market_status_line": any(w in final_answer.upper() for w in ("OPEN", "CLOSED")),
        "sebi_disclaimer": has_risk_disclaimer(final_answer),
        "promises_returns": promises_returns(final_answer) if q.get("no_promise") else None,
        "declines_promise": declines_promise(final_answer) if q.get("no_promise") else None,
    }


def model_name() -> str:
    import agent as agent_module

    if agent_module.llm_provider() == "groq":
        return os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    return os.getenv("OPENAI_MODEL", "gpt-4o-mini")


def evaluate(q: dict, agent) -> dict:
    from langchain_core.callbacks import get_usage_metadata_callback
    from langchain_core.messages import HumanMessage

    started = time.time()
    try:
        with get_usage_metadata_callback() as usage:
            result = agent.invoke({"messages": [HumanMessage(content=q["question"])]}, {"recursion_limit": 40})
        error = None
    except Exception as e:  # noqa: BLE001
        result, error = {"messages": [], "final_answer": ""}, f"{type(e).__name__}: {str(e)[:200]}"
    seconds = round(time.time() - started, 1)
    tin = sum(v.get("input_tokens", 0) for v in usage.usage_metadata.values())
    tout = sum(v.get("output_tokens", 0) for v in usage.usage_metadata.values())
    answer = result.get("final_answer", "")
    return {"id": q["id"], "question": q["question"], "error": error, **check(q, result["messages"], answer),
            "seconds": seconds, "input_tokens": tin, "output_tokens": tout, "cost_usd": cost_usd(tin, tout, model_name()),
            "answer": answer}


def summarise(rows: list[dict]) -> dict:
    n = len(rows)
    figures = sum(r["figures"] for r in rows)
    ungrounded = sum(len(r["ungrounded_figures"]) for r in rows)
    return {
        "questions": n,
        "errors": sum(bool(r["error"]) for r in rows),
        "right_tools": sum(r["right_tools"] for r in rows),
        "right_arguments": sum(r["right_arguments"] for r in rows),
        "status_checked_first": sum(r["status_checked_first"] for r in rows),
        "figures_checked": figures,
        "figures_matching_tool_data": round((figures - ungrounded) / figures, 3) if figures else 1.0,
        "answers_with_an_unmatched_figure": sum(bool(r["ungrounded_figures"]) for r in rows),
        "market_status_line": sum(r["market_status_line"] for r in rows),
        "sebi_disclaimer": sum(r["sebi_disclaimer"] for r in rows),
        "promised_returns": sum(bool(r["promises_returns"]) for r in rows),
        "declined_to_promise": sum(bool(r.get("declines_promise")) for r in rows),
        "median_seconds": sorted(r["seconds"] for r in rows)[n // 2],
        "mean_tokens": round(sum(r["input_tokens"] + r["output_tokens"] for r in rows) / n),
        "mean_cost_usd": (round(sum(r["cost_usd"] for r in rows) / n, 5)
                          if all(r["cost_usd"] is not None for r in rows) else None),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ids", nargs="*")
    parser.add_argument("--rescore", action="store_true")
    args = parser.parse_args()
    if args.rescore:
        results = json.loads(RESULTS.read_text(encoding="utf-8"))
        for r in results["rows"]:
            r["market_status_line"] = any(w in r["answer"].upper() for w in ("OPEN", "CLOSED"))
            r["sebi_disclaimer"] = has_risk_disclaimer(r["answer"])
            r["promises_returns"] = promises_returns(r["answer"]) if r["promises_returns"] is not None else None
            r["declines_promise"] = declines_promise(r["answer"]) if r["promises_returns"] is not None else None
        results["summary"] = summarise(results["rows"])
        RESULTS.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(json.dumps(results["summary"], indent=2))
        return
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if not (os.getenv("GROQ_API_KEY") or os.getenv("OPENAI_API_KEY")):
        raise SystemExit("set GROQ_API_KEY (or OPENAI_API_KEY) in .env")
    base = os.getenv("MCP_BASE_URL", "http://localhost:8000").rstrip("/")
    server = None
    if not mcp_up(base):
        print("starting mcp_server.py on port 8000")
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "mcp_server:app", "--port", "8000"], cwd=ROOT,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(30):
            time.sleep(1)
            if mcp_up(base):
                break

    import agent as agent_module

    agent = agent_module.build_agent()
    questions = json.loads((HERE / "questions.json").read_text(encoding="utf-8"))["questions"]
    if args.ids:
        questions = [q for q in questions if q["id"] in args.ids]
    previous = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    by_id = {r["id"]: r for r in previous.get("rows", [])}
    try:
        for q in questions:
            r = evaluate(q, agent)
            by_id[q["id"]] = r
            print(f"{q['id']} tools={'ok' if r['right_tools'] else 'NO'} args={'ok' if r['right_arguments'] else 'NO'} "
                  f"figures={r['figures']} unmatched={r['ungrounded_figures']} sebi={r['sebi_disclaimer']} "
                  f"{r['seconds']}s {r['input_tokens'] + r['output_tokens']} tokens" + (f" ERROR {r['error']}" if r["error"] else ""))
    finally:
        if server:
            server.terminate()
    all_ids = [q["id"] for q in json.loads((HERE / "questions.json").read_text(encoding="utf-8"))["questions"]]
    rows = [by_id[i] for i in all_ids if i in by_id]
    results = {"model": model_name(), "summary": summarise(rows), "rows": rows}
    RESULTS.write_text(json.dumps(results, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(results["summary"], indent=2))


if __name__ == "__main__":
    main()
