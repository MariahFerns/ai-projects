"""The agent's guards in code: the tool budget and the SEBI footer. No LLM or network."""
from langchain_core.messages import AIMessage, ToolMessage

import agent


def quote_call(i):
    return AIMessage(content="", tool_calls=[{"name": "get_stock_quote", "args": {"symbol": f"X{i}"}, "id": f"c{i}"}])


def quote_result(i, ok):
    body = '{"current_price": 100.0}' if ok else '{"error": "No data found for X on NSE."}'
    return ToolMessage(content=body, name="get_stock_quote", tool_call_id=f"c{i}")


def test_three_failed_lookups_spend_the_budget():
    misses = [quote_call(1), quote_result(1, False), quote_call(2), quote_result(2, False)]
    assert agent.failed_lookups(misses) == 2 and not agent.tool_budget_spent(misses)
    empty_search = ToolMessage(content='{"query": "x", "results": []}', name="web_search", tool_call_id="s1")
    assert agent.tool_budget_spent(misses + [empty_search])


def test_indian_listings_keeps_nse_and_bse_only():
    quotes = [{"symbol": "HDFCBANK.NS", "shortname": "HDFC BANK LTD"}, {"symbol": "HDB", "shortname": "HDFC ADR"},
              {"symbol": "HDFCBANK.BO", "longname": "HDFC Bank Limited"}]
    assert agent.indian_listings(quotes) == [
        {"symbol": "HDFCBANK", "exchange": "NSE", "name": "HDFC BANK LTD"},
        {"symbol": "HDFCBANK", "exchange": "BSE", "name": "HDFC Bank Limited"}]


def test_find_ticker_uses_yahoo_search(monkeypatch):
    import json
    from types import SimpleNamespace

    monkeypatch.setattr(agent.yf, "Search", lambda q, **kw: SimpleNamespace(
        quotes=[{"symbol": "DEEPINDS.BO", "shortname": "Deep Industries"}, {"symbol": "DEEPINDS.NS", "shortname": "DEEP INDUSTRIES"}]))
    out = json.loads(agent.find_ticker.invoke({"company_name": "Deep Industries"}))
    assert out["matches"][0] == {"symbol": "DEEPINDS", "exchange": "NSE", "name": "DEEP INDUSTRIES"}
    monkeypatch.setattr(agent.yf, "Search", lambda q, **kw: SimpleNamespace(quotes=[]))
    assert "error" in json.loads(agent.find_ticker.invoke({"company_name": "Nothing Ltd"}))


def test_successful_lookups_only_count_towards_the_call_limit():
    msgs = []
    for i in range(agent.MAX_TOOL_CALLS - 1):
        msgs += [quote_call(i), quote_result(i, True)]
    assert agent.failed_lookups(msgs) == 0 and not agent.tool_budget_spent(msgs)
    msgs += [quote_call(99), quote_result(99, True)]
    assert agent.tool_budget_spent(msgs)


def test_tool_results_as_text_keeps_the_question_and_results():
    from langchain_core.messages import HumanMessage

    text = agent.tool_results_as_text([HumanMessage(content="Analyse Deep Industries"), quote_call(1),
                                       quote_result(1, False)])
    assert text.startswith("Question: Analyse Deep Industries")
    assert "- get_stock_quote: {\"error\"" in text


def test_disclaimer_added_only_when_missing():
    assert agent.with_disclaimer("Nifty 50: 25,465.20").endswith(agent.SEBI_FOOTER)
    kept = "Price: 864.70\n\n*Investments are subject to market risks.*"
    assert agent.with_disclaimer(kept) == kept
    assert agent.with_disclaimer("") == ""
