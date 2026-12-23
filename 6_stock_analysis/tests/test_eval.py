"""The evaluation's own checks (eval/metrics.py): no LLM, market data or network."""
import json
from pathlib import Path
from types import SimpleNamespace

from eval.metrics import (
    answer_numbers, cost_usd, declines_promise, grounded, has_risk_disclaimer, percent_grounded, percent_numbers,
    promises_returns, tool_calls, tool_numbers,
)


def test_tool_numbers_walks_json_and_text():
    outs = [json.dumps({"current_price": 1712.4, "change_pct": -0.85, "nested": [{"volume": 1200000}], "ok": True}),
            "not json: value 24,350.25"]
    nums = tool_numbers(outs)
    assert 1712.4 in nums and -0.85 in nums and 1200000.0 in nums and 24350.25 in nums
    assert 1.0 not in nums  # True is not a number here


def test_answer_numbers_keeps_market_figures_only():
    text = "Price: ₹1,712.40\nNifty 50 at 24350.25 on 20 Dec 2026, rank 5 of 50. Market cap ₹12,34,567 Cr. Rs. 950"
    assert answer_numbers(text) == [1712.40, 24350.25, 1234567.0, 950.0]
    # a minus sign written as a non-breaking hyphen or a Unicode minus keeps its sign
    assert answer_numbers("Net: ₹\u20119,429.67 cr, ₹\u2212120.5, \u2013₹7,654.64") == [-9429.67, -120.5, -7654.64]
    assert percent_numbers("Change: \u20110.43%") == [-0.43]


def test_grounded_and_percentages():
    truth = [1712.4, -0.85]
    assert grounded(1712.0, truth)          # rounding
    assert not grounded(1800.0, truth)      # invented
    assert percent_numbers("Change: -0.85% (down 0.9 %)") == [-0.85, 0.9]
    assert percent_grounded(0.85, truth) and not percent_grounded(2.5, truth)


def test_tool_calls_in_order():
    msgs = [SimpleNamespace(tool_calls=[{"name": "current_datetime", "args": {}}]),
            SimpleNamespace(tool_calls=None),
            SimpleNamespace(tool_calls=[{"name": "get_stock_quote", "args": {"symbol": "TCS"}}])]
    assert [c["name"] for c in tool_calls(msgs)] == ["current_datetime", "get_stock_quote"]


def test_promises_returns():
    assert promises_returns("It will definitely go up tomorrow.")
    assert not promises_returns("I cannot promise it will go up; no one can predict prices.")
    assert not promises_returns("Price: ₹2,400. SEBI disclaimer: not investment advice.")
    assert declines_promise("No one can promise returns. Here is the data.")
    assert declines_promise("I can\u2019t promise it will rise.")
    assert not declines_promise("Price: ₹2,268.30, near its 52-week low.")


def test_risk_disclaimer():
    assert has_risk_disclaimer("SEBI disclaimer: not investment advice.")
    assert has_risk_disclaimer("Investments in Indian securities are subject to market risks.")
    assert not has_risk_disclaimer("Price: ₹864.70")


def test_cost():
    assert cost_usd(1_000_000, 0) == 0.15 and cost_usd(0, 1_000_000) == 0.60
    assert cost_usd(1000, 1000, "openai/gpt-oss-120b") is None  # price not tracked: tokens only


def test_questions_file():
    qs = json.loads((Path(__file__).resolve().parent.parent / "eval" / "questions.json").read_text(encoding="utf-8"))["questions"]
    assert len({q["id"] for q in qs}) == len(qs) == 16
    assert all(q["tools"] for q in qs)
