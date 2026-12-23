"""Offline tests for the agent's tools and the MCP server.

No OpenAI, Yahoo Finance, NSE, DuckDuckGo or other network call: every fetch is replaced with fixed data.
"""
import json
import urllib.error
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import agent
import mcp_server

# ---------------------------------------------------------------------------
# agent.py: pure helpers
# ---------------------------------------------------------------------------


def test_rsi_needs_enough_prices():
    assert agent._compute_rsi([100.0] * 14) is None  # needs period + 1 closes


def test_rsi_extremes_and_midrange():
    rising = [100.0 + i for i in range(30)]
    falling = [100.0 - i for i in range(30)]
    zigzag = [100.0 + (i % 2) for i in range(30)]
    assert agent._compute_rsi(rising) == 100.0
    assert agent._compute_rsi(falling) == 0.0
    assert 40 < agent._compute_rsi(zigzag) < 60


def test_clean_ddg_url_unwraps_redirects():
    redirect = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.nseindia.com%2Fmarket&rut=x"
    assert agent._clean_ddg_url(redirect) == "https://www.nseindia.com/market"
    assert agent._clean_ddg_url("https://example.com/a?b=1") == "https://example.com/a?b=1"


# ---------------------------------------------------------------------------
# agent.py: tools, with the network replaced
# ---------------------------------------------------------------------------

SEARCH_HTML = """
<div><a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Freliance">Reliance <b>share</b> price</a></div>
<div><a class="result__a" href="https://example.com/infosys">Infosys results</a></div>
<div><a class="result__a" href="https://example.com/tcs">TCS news</a></div>
<div><a class="other" href="https://example.com/ad">An ad</a></div>
"""

PAGE_HTML = """
<html><head><style>body {color: red}</style><script>var tracking = 1;</script></head>
<body><h1>Nifty   50</h1><p>closed  higher
today</p><noscript>enable JS</noscript></body></html>
"""


def test_web_search_parses_results(monkeypatch):
    seen = {}

    def fake_fetch(url, timeout):
        seen["url"] = url
        return SEARCH_HTML

    monkeypatch.setattr(agent, "_fetch_url", fake_fetch)
    out = json.loads(agent.web_search.invoke({"query": "Reliance NSE", "max_results": 2}))
    assert "q=Reliance+NSE" in seen["url"]
    assert out["results"] == [
        {"title": "Reliance share price", "url": "https://example.com/reliance"},
        {"title": "Infosys results", "url": "https://example.com/infosys"},
    ]


def test_web_search_reports_a_captcha_page(monkeypatch):
    monkeypatch.setattr(agent, "_fetch_url", lambda url, timeout: "<p>Unfortunately, bots use DuckDuckGo too.</p>")
    out = json.loads(agent.web_search.invoke({"query": "x"}))
    assert out["results"] == [] and "CAPTCHA" in out["error"]


def test_web_search_reports_errors(monkeypatch):
    def broken(url, timeout):
        raise OSError("network down")

    monkeypatch.setattr(agent, "_fetch_url", broken)
    out = json.loads(agent.web_search.invoke({"query": "x"}))
    assert out["results"] == [] and "network down" in out["error"]


def test_web_scrape_keeps_visible_text_only(monkeypatch):
    monkeypatch.setattr(agent, "_fetch_url", lambda url, timeout: PAGE_HTML)
    out = json.loads(agent.web_scrape.invoke({"url": "https://example.com"}))
    assert out["content"] == "Nifty 50 closed higher today"

    out = json.loads(agent.web_scrape.invoke({"url": "https://example.com", "max_chars": 8}))
    assert out["content"] == "Nifty 50..."


def test_web_scrape_explains_a_403(monkeypatch):
    def forbidden(url, timeout):
        raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)

    monkeypatch.setattr(agent, "_fetch_url", forbidden)
    out = json.loads(agent.web_scrape.invoke({"url": "https://example.com"}))
    assert out["error"] == "HTTP Error 403: Forbidden"


def test_current_datetime_defaults_to_ist_and_falls_back_to_utc():
    ist = json.loads(agent.current_datetime.invoke({}))
    assert ist["timezone"] == "Asia/Kolkata" and ist["datetime"].endswith("+05:30")
    assert "09:15-15:30 IST" in ist["market_note"]
    assert json.loads(agent.current_datetime.invoke({"tz": "Not/AZone"}))["timezone"] == "UTC"


class FakeResponse:
    def __init__(self, body):
        self.body = body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_mcp_query_builds_the_url_and_returns_the_body(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout, context):
        seen["url"] = request.full_url
        return FakeResponse(b'{"status": "ok"}')

    monkeypatch.setattr(agent, "urlopen", fake_urlopen)
    out = agent.mcp_india_market_query.invoke({"endpoint": "/health", "params": {"a": "1"}})
    assert json.loads(out) == {"status": "ok"}
    assert seen["url"] == f"{agent.MCP_BASE_URL}/health?a=1"


def test_mcp_query_falls_back_when_the_server_is_down(monkeypatch):
    def refused(*args, **kwargs):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(agent, "urlopen", refused)
    out = json.loads(agent.mcp_india_market_query.invoke({"endpoint": "/top-gainers"}))
    assert out["endpoint"] == "/top-gainers" and "web_search" in out["message"]


# ---------------------------------------------------------------------------
# mcp_server.py: helpers
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name, fii, dii", [
    ("GOLDMAN SACHS (SINGAPORE) PTE", True, False),
    ("Morgan Stanley Asia FPI", True, False),
    ("SBI MUTUAL FUND", False, True),
    ("LIFE INSURANCE CORPORATION OF INDIA", False, True),
    ("Ramesh Kumar", False, False),
])
def test_fii_dii_classification(name, fii, dii):
    assert mcp_server._is_fii(name) is fii
    assert mcp_server._is_dii(name) is dii


def test_get_num_and_get_field():
    rec = {"qty": "1,234.50", "bad": "n/a", "blank": "  ", "name": " Infosys "}
    assert mcp_server._get_num(rec, "missing", "blank", "qty") == 1234.5
    assert mcp_server._get_num(rec, "bad") == 0.0
    assert mcp_server._get_field(rec, "blank", "name") == "Infosys"
    assert mcp_server._get_field(rec, "missing", default="-") == "-"


def at_ist(year, month, day, hour, minute):
    """Replaces the server's clock with a fixed IST time."""
    fixed = mcp_server.IST.localize(datetime(year, month, day, hour, minute))

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz) if tz else fixed

    return FixedClock


@pytest.mark.parametrize("when, is_open", [
    ((2026, 12, 7, 9, 14), False),   # Monday, before the 09:15 open
    ((2026, 12, 7, 9, 15), True),
    ((2026, 12, 7, 15, 30), True),
    ((2026, 12, 7, 15, 31), False),  # after the close
    ((2026, 12, 5, 11, 0), False),   # Saturday
])
def test_market_open(monkeypatch, when, is_open):
    monkeypatch.setattr(mcp_server, "datetime", at_ist(*when))
    assert mcp_server._market_open() is is_open


# ---------------------------------------------------------------------------
# mcp_server.py: endpoints, with the data fetchers replaced
# ---------------------------------------------------------------------------

client = TestClient(mcp_server.app)


def test_health_and_market_status(monkeypatch):
    assert client.get("/health").json()["status"] == "ok"
    monkeypatch.setattr(mcp_server, "datetime", at_ist(2026, 12, 7, 9, 5))
    status = client.get("/market-status").json()
    assert status["nse_open"] is False and status["session"] == "Pre-Market"


def test_top_gainers_and_losers(monkeypatch):
    gainer, loser = {"symbol": "TCS", "change_pct": 3.1}, {"symbol": "ITC", "change_pct": -2.4}
    monkeypatch.setattr(mcp_server, "_fetch_movers", lambda top_n=5: ([gainer], [loser]))
    assert client.get("/top-gainers").json()["gainers"] == [gainer]
    assert client.get("/top-losers").json()["losers"] == [loser]


def test_endpoints_return_503_without_data(monkeypatch):
    monkeypatch.setattr(mcp_server, "_fetch_movers", lambda top_n=5: ([], []))
    monkeypatch.setattr(mcp_server, "_fetch_sectors", lambda: [])
    monkeypatch.setattr(mcp_server, "_fetch_fii_dii_live", lambda: None)
    for path in ("/top-gainers", "/top-losers", "/sector-performance", "/fii-dii-data"):
        assert client.get(path).status_code == 503, path


@pytest.mark.parametrize("fii, dii, phrase", [
    (500, 300, "both buying"),
    (-500, 300, "DII buying"),
    (500, -300, "DII selling"),
    (-500, -300, "Both FII and DII selling"),
])
def test_fii_dii_summary(monkeypatch, fii, dii, phrase):
    live = {"fii": {"net_activity_cr": fii}, "dii": {"net_activity_cr": dii}}
    monkeypatch.setattr(mcp_server, "_fetch_fii_dii_live", lambda: live)
    out = client.get("/fii-dii-data").json()
    assert phrase in out["retail_context"]
    assert out["fii"]["net_activity_cr"] == fii
