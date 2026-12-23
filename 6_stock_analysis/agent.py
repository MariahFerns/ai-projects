from __future__ import annotations

import json
import os
import re
import ssl
import operator
import urllib.error

from html.parser import HTMLParser
from typing import Annotated, TypedDict
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from urllib.request import Request, urlopen

import yfinance as yf
import pandas as pd
import pytz

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph
from langgraph.prebuilt.tool_node import ToolNode

from datetime import datetime

from dotenv import load_dotenv
load_dotenv()

USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"
DEFAULT_SEARCH_RESULTS = 5
DEFAULT_SCRAPE_CHARS = 3500
WEB_VERIFY_SSL = os.getenv("WEB_VERIFY_SSL", "true").lower() in {"1", "true", "yes", "y"}

MCP_BASE_URL = os.getenv("MCP_BASE_URL", "http://localhost:8000").rstrip("/")
MCP_TIMEOUT_SECONDS = float(os.getenv("MCP_TIMEOUT_SECONDS", "15"))
MCP_VERIFY_SSL = os.getenv("MCP_VERIFY_SSL", "false").lower() in {"1", "true", "yes", "y"}


def _merge_dicts(a: dict, b: dict) -> dict:
    return {**a, **b}


class IndiaStockAgentState(TypedDict, total=False):
    messages: Annotated[list, operator.add]
    stock_notes: Annotated[dict, _merge_dicts]   # sym -> formatted markdown string
    final_answer: str


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._texts: list[str] = []
        self._ignore_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style", "noscript"}:
            self._ignore_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "noscript"} and self._ignore_depth:
            self._ignore_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._ignore_depth:
            return
        text = data.strip()
        if text:
            self._texts.append(text)

    def get_text(self) -> str:
        return " ".join(self._texts)


class _DuckDuckGoParser(HTMLParser):
    def __init__(self, max_results: int) -> None:
        super().__init__()
        self.max_results = max_results
        self.results: list[dict[str, str]] = []
        self._capture = False
        self._current_href: str | None = None
        self._text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag != "a":
            return
        attr_map = dict(attrs)
        class_value = attr_map.get("class", "")
        if "result__a" not in class_value:
            return
        self._capture = True
        self._current_href = attr_map.get("href")
        self._text_parts = []

    def handle_data(self, data: str) -> None:
        if self._capture:
            self._text_parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag != "a" or not self._capture:
            return
        title = "".join(self._text_parts).strip()
        href = self._current_href or ""
        if title and href and len(self.results) < self.max_results:
            self.results.append({"title": title, "url": _clean_ddg_url(href)})
        self._capture = False
        self._current_href = None
        self._text_parts = []


def _clean_ddg_url(raw_url: str) -> str:
    parsed = urlparse(raw_url)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path == "/l/":
        qs = parse_qs(parsed.query)
        if "uddg" in qs and qs["uddg"]:
            return unquote(qs["uddg"][0])
    return raw_url


def _fetch_url(url: str, timeout: float) -> str:
    request = Request(url, headers={"User-Agent": USER_AGENT})
    context = None
    if url.startswith("https") and not WEB_VERIFY_SSL:
        context = ssl._create_unverified_context()
    with urlopen(request, timeout=timeout, context=context) as response:
        return response.read().decode("utf-8", errors="ignore")


@tool("current_datetime")
def current_datetime(tz: str = "Asia/Kolkata", iso: bool = True) -> str:
    """
    Returns the current date and time in the specified timezone.

    Parameters:
    - tz (str): IANA timezone name. Defaults to "Asia/Kolkata" (IST, UTC+5:30).
      Other examples: "UTC", "America/New_York".
    - iso (bool): If True, returns ISO 8601 format. Default is True.

    Returns:
    - str: JSON with timezone, datetime, date, time, and NSE/BSE market hours note.
    """
    try:
        tz_obj = pytz.timezone(tz)
        now = datetime.now(tz_obj)
        tz_name = tz
    except pytz.UnknownTimeZoneError:
        tz_obj = pytz.utc
        now = datetime.now(tz_obj)
        tz_name = "UTC"

    payload = {
        "timezone": tz_name,
        "datetime": now.isoformat() if iso else now.strftime("%Y-%m-%d %H:%M:%S"),
        "date": now.date().isoformat(),
        "time": now.time().strftime("%H:%M:%S"),
        "market_note": "NSE/BSE trading hours: Mon-Fri 09:15-15:30 IST (pre-market 09:00-09:15 IST)",
    }
    return json.dumps(payload, ensure_ascii=True)


@tool("web_search")
def web_search(query: str, max_results: int = DEFAULT_SEARCH_RESULTS) -> str:
    """
    Perform a web search using DuckDuckGo and return parsed results.

    Args:
        query (str): The search query. Include "India" or "NSE" for India-specific results.
        max_results (int): Maximum number of results to return. Default is 5.

    Returns:
        str: JSON with query and list of {title, url} results.
    """
    try:
        encoded = urlencode({"q": query})
        url = f"https://duckduckgo.com/html/?{encoded}"
        html = _fetch_url(url, timeout=30)
        if "bots use DuckDuckGo too" in html:
            return json.dumps({"query": query, "results": [], "error": (
                "Web search is unavailable: the search engine asked for a CAPTCHA. Don't retry it; use "
                "find_ticker for ticker symbols and the other tools for data.")}, ensure_ascii=True)
        parser = _DuckDuckGoParser(max_results=max_results)
        parser.feed(html)
        payload = {"query": query, "results": parser.results}
        return json.dumps(payload, ensure_ascii=True)
    except Exception as e:
        return json.dumps({"query": query, "results": [], "error": str(e)}, ensure_ascii=True)


@tool("web_scrape")
def web_scrape(url: str, max_chars: int = DEFAULT_SCRAPE_CHARS) -> str:
    """
    Scrape a webpage and return extracted text.

    Parameters:
    - url (str): URL to scrape.
    - max_chars (int): Max characters to return. Default is 3500.

    Returns:
    - str: JSON with url and content fields.
    """
    try:
        html = _fetch_url(url, timeout=20)
        parser = _TextExtractor()
        parser.feed(html)
        text = re.sub(r"\s+", " ", parser.get_text()).strip()
        if len(text) > max_chars:
            text = text[:max_chars].rstrip() + "..."
        payload = {"url": url, "content": text}
        return json.dumps(payload, ensure_ascii=True)
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return json.dumps({
                "error": "HTTP Error 403: Forbidden",
                "message": "The website blocked the request. Try a different source.",
            }, ensure_ascii=True)
    except Exception as e:
        return json.dumps({
            "error": str(e),
            "message": "An error occurred while scraping the webpage.",
        }, ensure_ascii=True)


def indian_listings(quotes: list[dict]) -> list[dict]:
    """NSE (.NS) and BSE (.BO) listings from a Yahoo Finance search, as {symbol, exchange, name}."""
    found = []
    for q in quotes:
        symbol = str(q.get("symbol", ""))
        exchange = "NSE" if symbol.endswith(".NS") else "BSE" if symbol.endswith(".BO") else None
        if exchange:
            found.append({"symbol": symbol.rsplit(".", 1)[0], "exchange": exchange,
                          "name": q.get("longname") or q.get("shortname") or ""})
    return found


@tool("find_ticker")
def find_ticker(company_name: str) -> str:
    """
    Find the NSE/BSE ticker symbol for a company name, using Yahoo Finance's symbol search.
    Call this before get_stock_quote whenever you are not certain of the exact symbol.

    Args:
        company_name (str): The company's name, e.g. "Deep Industries", "Rajesh Exports".

    Returns:
        str: JSON with matches: [{symbol, exchange, name}], NSE first.
    """
    try:
        matches = indian_listings(yf.Search(company_name, max_results=8, news_count=0).quotes)
    except Exception as e:
        return json.dumps({"error": str(e), "company_name": company_name})
    if not matches:
        return json.dumps({"error": f"No NSE or BSE listing found for {company_name}.", "company_name": company_name})
    matches.sort(key=lambda m: m["exchange"] != "NSE")
    return json.dumps({"company_name": company_name, "matches": matches}, ensure_ascii=True)


@tool("get_stock_quote")
def get_stock_quote(symbol: str, exchange: str = "NSE") -> str:
    """
    Get the current stock quote for an Indian stock listed on NSE or BSE.

    Uses Yahoo Finance data. Data may be delayed by 15 minutes during market hours.

    Args:
        symbol (str): NSE/BSE ticker symbol without the exchange suffix.
                      Examples: "RELIANCE", "TCS", "INFY", "HDFCBANK", "WIPRO",
                                "TATAMOTORS", "BAJFINANCE", "ICICIBANK", "HINDUNILVR"
        exchange (str): "NSE" (default) or "BSE"

    Returns:
        str: JSON with current_price (INR), open, day_high, day_low, prev_close,
             change, change_pct, volume, 52_week_high, 52_week_low, market_cap_cr.
    """
    suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
    ticker_symbol = f"{symbol.upper().strip()}{suffix}"
    try:
        ticker = yf.Ticker(ticker_symbol)
        hist = ticker.history(period="2d")
        if hist.empty:
            return json.dumps({
                "error": f"No data found for {symbol} on {exchange}. Verify the symbol is correct.",
                "hint": "NSE symbols examples: RELIANCE, TCS, INFY, HDFCBANK, TATAMOTORS"
            })

        latest = hist.iloc[-1]
        prev_close = float(hist.iloc[-2]["Close"]) if len(hist) >= 2 else None
        current_price = round(float(latest["Close"]), 2)
        change = round(current_price - prev_close, 2) if prev_close else None
        change_pct = round((change / prev_close) * 100, 2) if (change is not None and prev_close) else None

        year_high = year_low = market_cap_cr = None
        try:
            fi = ticker.fast_info
            year_high = round(float(fi.year_high), 2) if fi.year_high else None
            year_low = round(float(fi.year_low), 2) if fi.year_low else None
            market_cap_cr = round(float(fi.market_cap) / 1e7, 2) if fi.market_cap else None
        except Exception:
            pass

        payload = {
            "symbol": symbol.upper(),
            "exchange": exchange.upper(),
            "currency": "INR",
            "current_price": current_price,
            "open": round(float(latest["Open"]), 2),
            "day_high": round(float(latest["High"]), 2),
            "day_low": round(float(latest["Low"]), 2),
            "prev_close": round(prev_close, 2) if prev_close else None,
            "change": change,
            "change_pct": change_pct,
            "volume": int(latest["Volume"]),
            "52_week_high": year_high,
            "52_week_low": year_low,
            "market_cap_cr": market_cap_cr,
            "data_note": "Prices from Yahoo Finance. May be delayed up to 15 minutes.",
        }
        return json.dumps(payload, ensure_ascii=True)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol, "exchange": exchange})


@tool("get_index_value")
def get_index_value(index_name: str) -> str:
    """
    Get the current value of a major Indian stock market index.

    Supported indices:
    - "NIFTY50" or "NIFTY 50"   → NSE Nifty 50
    - "SENSEX" or "BSE SENSEX"  → BSE Sensex
    - "NIFTYBANK" or "NIFTY BANK" → Nifty Bank
    - "NIFTYIT" or "NIFTY IT"   → Nifty IT
    - "NIFTYMIDCAP"             → Nifty Midcap 50
    - "NIFTYSMALLCAP"           → Nifty Smallcap 100

    Args:
        index_name (str): Index name (case-insensitive).

    Returns:
        str: JSON with value, change, change_pct, day_high, day_low, as_of_date. All in INR.
    """
    index_map = {
        "NIFTY50": "^NSEI",
        "NIFTY 50": "^NSEI",
        "NIFTY": "^NSEI",
        "SENSEX": "^BSESN",
        "BSE SENSEX": "^BSESN",
        "NIFTYBANK": "^NSEBANK",
        "NIFTY BANK": "^NSEBANK",
        "NIFTYIT": "^CNXIT",
        "NIFTY IT": "^CNXIT",
        "NIFTYMIDCAP": "^NSEMDCP50",
        "NIFTY MIDCAP": "^NSEMDCP50",
        "NIFTYSMALLCAP": "^CNXSC",
        "NIFTY SMALLCAP": "^CNXSC",
    }
    key = index_name.upper().strip()
    ticker_symbol = index_map.get(key)
    if not ticker_symbol:
        return json.dumps({
            "error": f"Unknown index: {index_name}",
            "supported": list(index_map.keys()),
        })
    try:
        ticker = yf.Ticker(ticker_symbol)
        hist = ticker.history(period="2d")
        if hist.empty:
            return json.dumps({"error": f"No data found for {index_name}"})

        latest = hist.iloc[-1]
        prev_close = float(hist.iloc[-2]["Close"]) if len(hist) >= 2 else None
        change = round(float(latest["Close"]) - prev_close, 2) if prev_close else None
        change_pct = round((change / prev_close) * 100, 2) if (change is not None and prev_close) else None

        payload = {
            "index": index_name.upper(),
            "currency": "INR",
            "value": round(float(latest["Close"]), 2),
            "open": round(float(latest["Open"]), 2),
            "day_high": round(float(latest["High"]), 2),
            "day_low": round(float(latest["Low"]), 2),
            "prev_close": round(prev_close, 2) if prev_close else None,
            "change": change,
            "change_pct": change_pct,
            "as_of_date": hist.index[-1].strftime("%Y-%m-%d"),
        }
        return json.dumps(payload, ensure_ascii=True)
    except Exception as e:
        return json.dumps({"error": str(e), "index": index_name})


def _compute_rsi(closes: list, period: int = 14) -> float | None:
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0.0))
        losses.append(abs(min(d, 0.0)))
    avg_g = sum(gains[:period]) / period
    avg_l = sum(losses[:period]) / period
    for i in range(period, len(gains)):
        avg_g = (avg_g * (period - 1) + gains[i]) / period
        avg_l = (avg_l * (period - 1) + losses[i]) / period
    if avg_l == 0:
        return 100.0
    return round(100 - (100 / (1 + avg_g / avg_l)), 1)


@tool("analyze_fundamentals")
def analyze_fundamentals(symbol: str, exchange: str = "NSE") -> str:
    """
    Fetch deep fundamental metrics for an Indian stock and assess hype risk.

    Use this tool to:
    - Evaluate if a stock is overvalued vs its fundamentals (P/E, P/B, ROE)
    - Detect hype signals: unusual volume spikes, price near 52-week high after a sharp run-up
    - Find genuinely undervalued stocks with solid financials
    - Compare debt levels, earnings growth, and dividend yield

    Args:
        symbol (str): NSE/BSE ticker (e.g. "RELIANCE", "KPITTECH", "CDSL")
        exchange (str): "NSE" (default) or "BSE"

    Returns:
        str: JSON with valuation ratios, financial health, growth metrics, hype signals,
             and an overall hype_risk rating (Low / Medium / High).
    """
    suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
    try:
        ticker = yf.Ticker(f"{symbol.upper().strip()}{suffix}")
        info = ticker.info
        if not info or not info.get("regularMarketPrice") and not info.get("currentPrice"):
            return json.dumps({"error": f"No data for {symbol}. Check the symbol."})

        price = info.get("currentPrice") or info.get("regularMarketPrice")
        week52_high = info.get("fiftyTwoWeekHigh")
        week52_low = info.get("fiftyTwoWeekLow")
        avg_volume = info.get("averageVolume")
        curr_volume = info.get("regularMarketVolume")
        pe = info.get("trailingPE")

        # RSI + momentum sustainability analysis (feeds reversal-risk detection below)
        rsi: float | None = None
        weekly_return: float | None = None
        monthly_return: float | None = None
        weekly_vol_ratio: float | None = None
        try:
            hist = ticker.history(period="3mo")
            if not hist.empty and len(hist) >= 5:
                closes = hist["Close"].tolist()
                volumes = hist["Volume"].tolist()
                if len(closes) >= 15:
                    rsi = _compute_rsi(closes)
                if len(closes) >= 5:
                    weekly_return = round((closes[-1] - closes[-5]) / closes[-5] * 100, 2)
                if len(closes) >= 20:
                    monthly_return = round((closes[-1] - closes[-20]) / closes[-20] * 100, 2)
                if len(volumes) >= 5 and sum(volumes) > 0:
                    last_week_avg = sum(volumes[-5:]) / 5
                    full_avg = sum(volumes) / len(volumes)
                    if full_avg > 0:
                        weekly_vol_ratio = round(last_week_avg / full_avg, 2)
        except Exception:
            pass

        hype_signals: list[str] = []
        genuine_signals: list[str] = []

        # --- hype detection ---
        if price and week52_high:
            pct_below_high = (week52_high - price) / week52_high * 100
            if pct_below_high < 3:
                hype_signals.append("Trading within 3% of 52-week high — elevated momentum, check if supported by earnings")
        if price and week52_low:
            pct_from_low = (price - week52_low) / week52_low * 100 if week52_low else 0
            if pct_from_low > 150:
                hype_signals.append(f"Price up {pct_from_low:.0f}% from 52-week low — verify if growth-driven or sentiment-driven")
        if avg_volume and curr_volume and avg_volume > 0:
            vol_ratio = curr_volume / avg_volume
            if vol_ratio > 3:
                hype_signals.append(f"Volume is {vol_ratio:.1f}x the 3-month average — unusual activity detected")
        if pe and pe > 80:
            hype_signals.append(f"P/E of {pe:.1f} is very high — requires very strong earnings growth to justify; check forward P/E")
        if pe and pe < 0:
            hype_signals.append("Negative P/E — company is currently loss-making; focus on revenue growth and path to profitability")

        # --- RSI overbought / reversal risk ---
        if rsi is not None:
            if rsi > 80:
                hype_signals.append(
                    f"RSI {rsi} — extremely overbought; top gainers at this RSI level frequently reverse "
                    f"to top losers within 1–2 weeks, especially micro/small-caps with no fundamental catalyst"
                )
            elif rsi > 70:
                hype_signals.append(
                    f"RSI {rsi} — overbought; momentum may be exhausted; watch for bearish candlestick "
                    f"confirmation (Evening Star, Bearish Engulfing) as early reversal warning"
                )

        # --- Weekly momentum sustainability (gainer → loser prediction) ---
        mkt_cap_raw = info.get("marketCap") or 0
        if weekly_return is not None and monthly_return is not None:
            avg_weekly_over_month = monthly_return / 4
            # Flag when this week's gain is 3× the average weekly gain over the past month
            if weekly_return > max(20, avg_weekly_over_month * 3):
                if mkt_cap_raw < 50_000_000_000:  # < ₹500 Cr micro/small-cap
                    hype_signals.append(
                        f"This week's gain ({weekly_return:.1f}%) is far above its recent weekly average "
                        f"({avg_weekly_over_month:.1f}%/week over last month) on a micro/small-cap — "
                        f"pattern seen in stocks that flip from top-gainers to top-losers the following week; "
                        f"verify a hard catalyst (earnings beat, major order) before chasing"
                    )
                elif weekly_return > 35:
                    hype_signals.append(
                        f"This week's gain ({weekly_return:.1f}%) far outpaces month-to-date weekly average "
                        f"({avg_weekly_over_month:.1f}%) — mean-reversion risk is high without a strong catalyst"
                    )
        elif weekly_return is not None and weekly_return > 20 and mkt_cap_raw < 50_000_000_000:
            hype_signals.append(
                f"Up {weekly_return:.1f}% in 5 sessions on a micro/small-cap — "
                f"verify a fundamental catalyst before chasing; these moves often reverse sharply"
            )

        # --- Volume-price divergence (weak conviction on the move) ---
        if weekly_vol_ratio is not None and weekly_return is not None:
            if weekly_return > 10 and weekly_vol_ratio < 0.5:
                hype_signals.append(
                    f"Price up {weekly_return:.1f}% but weekly volume only {weekly_vol_ratio:.1f}× the 3-month average — "
                    f"thin participation; move lacks institutional conviction and is prone to reversal"
                )
            elif weekly_return > 15 and weekly_vol_ratio > 5:
                hype_signals.append(
                    f"Volume spike {weekly_vol_ratio:.1f}× on a {weekly_return:.1f}% gain — "
                    f"extreme activity; if operator/retailer-driven without fundamental news, expect sharp reversal"
                )

        # --- Compute momentum sustainability verdict ---
        is_high_reversal = (
            (rsi is not None and rsi > 70)
            and (weekly_return is not None and weekly_return > 20)
            and mkt_cap_raw < 50_000_000_000
        )
        is_moderate_risk = (
            (rsi is not None and rsi > 60)
            or (weekly_return is not None and weekly_return > 15)
        )
        if is_high_reversal:
            sustainability = (
                "LOW — RSI overbought + large weekly gain on a micro/small-cap. "
                "High probability of reversal next week. Look for a bearish pattern or volume dry-up as entry signal for exit."
            )
        elif is_moderate_risk:
            sustainability = (
                "MODERATE — Some momentum stretch detected. "
                "Monitor closely; a bearish candlestick or volume drop would confirm reversal."
            )
        else:
            sustainability = "ADEQUATE — No major near-term reversal signals based on available data."

        # --- genuine value signals ---
        roe = info.get("returnOnEquity")
        debt_eq = info.get("debtToEquity")
        rev_growth = info.get("revenueGrowth")
        earn_growth = info.get("earningsGrowth")
        if roe and roe > 0.15:
            genuine_signals.append(f"ROE of {roe*100:.1f}% — strong returns on shareholder capital")
        if debt_eq is not None and debt_eq < 50:
            genuine_signals.append(f"Low debt/equity of {debt_eq/100:.2f} — financially conservative balance sheet")
        if rev_growth and rev_growth > 0.15:
            genuine_signals.append(f"Revenue growing at {rev_growth*100:.1f}% YoY — strong top-line momentum")
        if earn_growth and earn_growth > 0.20:
            genuine_signals.append(f"Earnings growing at {earn_growth*100:.1f}% YoY — improving profitability")
        mkt_cap = info.get("marketCap")
        if mkt_cap and mkt_cap < 20_000_000_000:  # < ₹200 Cr
            genuine_signals.append("Small-cap stock — higher risk but potential for multi-bagger returns if fundamentals hold")

        hype_count = len(hype_signals)
        hype_risk = "High" if hype_count >= 2 else "Medium" if hype_count == 1 else "Low"

        payload = {
            "symbol": symbol.upper(),
            "exchange": exchange.upper(),
            "name": info.get("longName", ""),
            "sector": info.get("sector", ""),
            "industry": info.get("industry", ""),
            "currency": "INR",
            "valuation": {
                "pe_trailing": round(pe, 2) if pe else None,
                "pe_forward": round(info["forwardPE"], 2) if info.get("forwardPE") else None,
                "pb_ratio": round(info["priceToBook"], 2) if info.get("priceToBook") else None,
                "ps_ratio": round(info["priceToSalesTrailing12Months"], 2) if info.get("priceToSalesTrailing12Months") else None,
                "ev_ebitda": round(info["enterpriseToEbitda"], 2) if info.get("enterpriseToEbitda") else None,
            },
            "financial_health": {
                "debt_to_equity": round(debt_eq / 100, 2) if debt_eq is not None else None,
                "current_ratio": round(info["currentRatio"], 2) if info.get("currentRatio") else None,
                "roe_pct": round(roe * 100, 2) if roe else None,
                "roa_pct": round(info["returnOnAssets"] * 100, 2) if info.get("returnOnAssets") else None,
                "gross_margin_pct": round(info["grossMargins"] * 100, 2) if info.get("grossMargins") else None,
                "profit_margin_pct": round(info["profitMargins"] * 100, 2) if info.get("profitMargins") else None,
            },
            "growth": {
                "revenue_growth_yoy_pct": round(rev_growth * 100, 2) if rev_growth else None,
                "earnings_growth_yoy_pct": round(earn_growth * 100, 2) if earn_growth else None,
                "eps_ttm": round(info["trailingEps"], 2) if info.get("trailingEps") else None,
            },
            "market_data": {
                "price_inr": round(price, 2),
                "market_cap_cr": round(mkt_cap / 1e7, 0) if mkt_cap else None,
                "52_week_high": week52_high,
                "52_week_low": week52_low,
                "pct_below_52w_high": round((week52_high - price) / week52_high * 100, 1) if (price and week52_high) else None,
                "dividend_yield_pct": round(info["dividendYield"] * 100, 2) if info.get("dividendYield") else None,
                "beta": round(info["beta"], 2) if info.get("beta") else None,
                "avg_volume_3mo": avg_volume,
                "volume_ratio_vs_avg": round(curr_volume / avg_volume, 2) if (curr_volume and avg_volume and avg_volume > 0) else None,
            },
            "hype_assessment": {
                "hype_risk": hype_risk,
                "hype_signals": hype_signals,
                "genuine_value_signals": genuine_signals,
                "verdict": (
                    "Exercise caution — multiple hype signals detected. Verify with earnings reports before investing."
                    if hype_risk == "High" else
                    "Moderate caution — one hype signal present. Cross-check with fundamentals."
                    if hype_risk == "Medium" else
                    "No major hype signals. Fundamentals appear the primary driver of current price."
                ),
            },
            "momentum_sustainability": {
                "rsi_14": rsi,
                "weekly_return_pct": weekly_return,
                "monthly_return_pct": monthly_return,
                "weekly_vol_ratio_vs_3mo": weekly_vol_ratio,
                "sustainability_verdict": sustainability,
            },
            "note": "Promoter holding % not available via yfinance — check NSE shareholding pattern for full picture.",
        }
        return json.dumps(payload, ensure_ascii=True)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


@tool("mcp_india_market_query")
def mcp_india_market_query(endpoint: str, params: dict | None = None) -> str:
    """
    Query the MCP server for structured Indian stock market data.

    Available endpoints:
    - "/market-status"            → NSE/BSE open/closed status with IST timestamps
    - "/top-gainers"              → Top 5 Nifty 50 gainers today
    - "/top-losers"               → Top 5 Nifty 50 losers today
    - "/sector-performance"       → Sector-wise % change across 8 sectors
    - "/mutual-funds/top-equity"  → Top 5 large-cap equity mutual funds by 1Y return
    - "/ipo-calendar"             → Upcoming and recently listed IPOs on NSE/BSE
    - "/fii-dii-data"             → Latest FII and DII net buy/sell activity
    - "/health"                   → Server health check

    Args:
        endpoint (str): MCP API endpoint path (e.g. "/top-gainers").
        params (dict, optional): Query parameters to include in the request.

    Returns:
        str: JSON-encoded response from the MCP server.
    """
    params = params or {}
    query = urlencode(params)
    url = f"{MCP_BASE_URL}{endpoint}"
    if query:
        url += f"?{query}"
    try:
        request = Request(url, headers={"User-Agent": USER_AGENT})
        context = None
        if url.startswith("https") and not MCP_VERIFY_SSL:
            context = ssl._create_unverified_context()
        with urlopen(request, timeout=MCP_TIMEOUT_SECONDS, context=context) as response:
            return response.read().decode("utf-8")
    except Exception as e:
        return json.dumps({"error": str(e), "endpoint": endpoint,
                           "message": "MCP server unavailable — try web_search instead."})


@tool("analyze_candlestick_patterns")
def analyze_candlestick_patterns(symbol: str, exchange: str = "NSE") -> str:
    """
    Detect classical candlestick patterns from the last 20 trading sessions.

    Use this when the user asks about chart patterns, technical analysis, or
    the likely future price direction of a specific stock.

    Args:
        symbol (str): NSE/BSE ticker (e.g. "RELIANCE", "TCS", "INFY")
        exchange (str): "NSE" (default) or "BSE"

    Returns:
        str: JSON with trend, all detected patterns (session date, name, sentiment,
             signal, direction), overall sentiment, and price-vs-SMA context.
    """
    suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
    try:
        hist = yf.Ticker(f"{symbol.upper()}{suffix}").history(period="3mo")
        if hist.empty or len(hist) < 5:
            return json.dumps({"error": f"Insufficient data for {symbol}."})

        hist["SMA20"] = hist["Close"].rolling(20).mean()
        df = hist.tail(20)

        o  = df["Open"].values
        h  = df["High"].values
        lv = df["Low"].values
        c  = df["Close"].values
        n  = len(c)

        def body(i):       return abs(c[i] - o[i])
        def upper_wick(i): return h[i] - max(o[i], c[i])
        def lower_wick(i): return min(o[i], c[i]) - lv[i]
        def rng(i):        return h[i] - lv[i]
        def green(i):      return c[i] > o[i]
        def red(i):        return c[i] < o[i]

        slope     = (c[-1] - c[0]) / c[0] * 100
        uptrend   = slope > 2
        downtrend = slope < -2

        patterns: list[dict] = []

        for i in range(2, n):
            # ── 3-candle ────────────────────────────────────────────────
            a, b_, d = i - 2, i - 1, i
            if red(a) and body(b_) < 0.3 * body(a) and green(d) and c[d] > (o[a] + c[a]) / 2:
                patterns.append({"session": str(df.index[i].date()), "pattern": "Morning Star",
                                  "sentiment": "Bullish",
                                  "signal": "Red → indecision → strong green above first midpoint — 3-candle bottom reversal.",
                                  "direction": "Upside reversal expected."})
            elif green(a) and body(b_) < 0.3 * body(a) and red(d) and c[d] < (o[a] + c[a]) / 2:
                patterns.append({"session": str(df.index[i].date()), "pattern": "Evening Star",
                                  "sentiment": "Bearish",
                                  "signal": "Green → indecision → sharp red below first midpoint — 3-candle top reversal.",
                                  "direction": "Downside reversal expected."})
            elif (green(a) and green(b_) and green(d)
                    and c[b_] > c[a] and c[d] > c[b_] and o[b_] > o[a] and o[d] > o[b_]):
                patterns.append({"session": str(df.index[i].date()), "pattern": "Three White Soldiers",
                                  "sentiment": "Strongly Bullish",
                                  "signal": "Three consecutive green candles with higher opens and closes — bulls in full control.",
                                  "direction": "Strong upward momentum likely to continue."})
            elif (red(a) and red(b_) and red(d)
                    and c[b_] < c[a] and c[d] < c[b_] and o[b_] < o[a] and o[d] < o[b_]):
                patterns.append({"session": str(df.index[i].date()), "pattern": "Three Black Crows",
                                  "sentiment": "Strongly Bearish",
                                  "signal": "Three consecutive red candles with lower opens and closes — bears in full control.",
                                  "direction": "Strong downward momentum likely to continue."})
            else:
                # ── 2-candle ────────────────────────────────────────────
                p, q = b_, d
                if red(p) and green(q) and o[q] <= c[p] and c[q] >= o[p]:
                    patterns.append({"session": str(df.index[i].date()), "pattern": "Bullish Engulfing",
                                      "sentiment": "Bullish",
                                      "signal": "Green body completely engulfs prior red body — buyers overwhelming sellers.",
                                      "direction": "Near-term upside reversal likely."})
                elif green(p) and red(q) and o[q] >= c[p] and c[q] <= o[p]:
                    patterns.append({"session": str(df.index[i].date()), "pattern": "Bearish Engulfing",
                                      "sentiment": "Bearish",
                                      "signal": "Red body completely engulfs prior green body — sellers overwhelming buyers.",
                                      "direction": "Near-term downside reversal likely."})
                elif (red(p) and green(q) and o[q] < lv[p]
                        and c[q] > (o[p] + c[p]) / 2 and c[q] < o[p]):
                    patterns.append({"session": str(df.index[i].date()), "pattern": "Piercing Line",
                                      "sentiment": "Bullish",
                                      "signal": "Opened below prior low but recovered past midpoint of red candle — buyers at support.",
                                      "direction": "Bullish momentum building."})
                elif (green(p) and red(q) and o[q] > h[p]
                        and c[q] < (o[p] + c[p]) / 2 and c[q] > o[p]):
                    patterns.append({"session": str(df.index[i].date()), "pattern": "Dark Cloud Cover",
                                      "sentiment": "Bearish",
                                      "signal": "Gapped above prior high but closed below midpoint — sellers at resistance.",
                                      "direction": "Bearish reversal signal."})
                elif (red(p) and green(q) and o[q] > c[p] and c[q] < o[p]
                        and body(q) < 0.5 * body(p)):
                    patterns.append({"session": str(df.index[i].date()), "pattern": "Bullish Harami",
                                      "sentiment": "Moderately Bullish",
                                      "signal": "Small green body inside prior large red body — early sign of buyers emerging.",
                                      "direction": "Possible reversal; needs confirmation."})
                else:
                    # ── 1-candle ────────────────────────────────────────
                    r_, bdy, uw, lw = rng(d), body(d), upper_wick(d), lower_wick(d)
                    if r_ > 0:
                        if bdy / r_ < 0.1:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Doji",
                                              "sentiment": "Neutral / Indecision",
                                              "signal": "Open ≈ close — neither side in control. Watch next session.",
                                              "direction": "Indecisive; wait for confirmation."})
                        elif lw > 2 * bdy and uw < 0.5 * bdy and downtrend:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Hammer",
                                              "sentiment": "Bullish",
                                              "signal": "Long lower wick in downtrend — sellers rejected, buyers recovering.",
                                              "direction": "Bullish reversal signal."})
                        elif uw > 2 * bdy and lw < 0.5 * bdy and uptrend:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Shooting Star",
                                              "sentiment": "Bearish",
                                              "signal": "Long upper wick in uptrend — buyers rejected at highs, exhaustion signal.",
                                              "direction": "Bearish reversal signal."})
                        elif uw > 2 * bdy and lw < 0.5 * bdy and downtrend:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Inverted Hammer",
                                              "sentiment": "Moderately Bullish",
                                              "signal": "Long upper wick in downtrend — early buying interest, confirmation needed.",
                                              "direction": "Possible bullish reversal."})
                        elif green(d) and bdy / r_ > 0.85:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Bullish Marubozu",
                                              "sentiment": "Strongly Bullish",
                                              "signal": "Large green candle, no wicks — bulls dominated the full session.",
                                              "direction": "Strong bullish momentum."})
                        elif red(d) and bdy / r_ > 0.85:
                            patterns.append({"session": str(df.index[i].date()), "pattern": "Bearish Marubozu",
                                              "sentiment": "Strongly Bearish",
                                              "signal": "Large red candle, no wicks — bears dominated the full session.",
                                              "direction": "Strong bearish momentum."})

        sma       = df["SMA20"].iloc[-1]
        sma_pos   = "Above 20 SMA" if (not pd.isna(sma) and c[-1] > sma) else "Below 20 SMA"
        trend_str = "Uptrend" if uptrend else "Downtrend" if downtrend else "Sideways"

        sentiments = [p["sentiment"] for p in patterns]
        bullish_n  = sum(1 for s in sentiments if "Bullish" in s)
        bearish_n  = sum(1 for s in sentiments if "Bearish" in s)
        overall    = ("Bullish" if bullish_n > bearish_n
                      else "Bearish" if bearish_n > bullish_n
                      else "Neutral")

        return json.dumps({
            "symbol": symbol.upper(),
            "sessions_analysed": n,
            "trend": trend_str,
            "price_vs_20sma": sma_pos,
            "patterns_detected": patterns,
            "overall_sentiment": overall,
            "source": "Yahoo Finance OHLCV data (last 20 trading sessions)",
        }, ensure_ascii=True)
    except Exception as e:
        return json.dumps({"error": str(e), "symbol": symbol})


# ---------------------------------------------------------------------------
# Stand-alone enrichment — mirrors enrichment_node inside build_agent()
# ---------------------------------------------------------------------------

GROQ_BASE_URL = "https://api.groq.com/openai/v1"  # Groq's OpenAI-compatible API


def llm_provider() -> str | None:
    """'groq' when GROQ_API_KEY is set (free tier), else 'openai' when OPENAI_API_KEY is set, else None."""
    if os.getenv("GROQ_API_KEY"):
        return "groq"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    return None


def make_chat_model(temperature: float = 0.2) -> ChatOpenAI:
    """The chat model for the agent and the news summaries. Groq is reached through ChatOpenAI with Groq's base URL."""
    if llm_provider() == "groq":
        return ChatOpenAI(api_key=os.environ["GROQ_API_KEY"], base_url=GROQ_BASE_URL,
                          model=os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"), temperature=temperature)
    if llm_provider() == "openai":
        return ChatOpenAI(api_key=os.environ["OPENAI_API_KEY"],
                          model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"), temperature=temperature)
    raise RuntimeError("Set GROQ_API_KEY (or OPENAI_API_KEY) in .env to run the India Stock multi-agent.")


_enrich_model: "ChatOpenAI | None" = None
_ENRICH_STOCK_PAGE_RE = re.compile(
    r"\b(share price today|stock price today|nse/bse|live price|live nse|"
    r"bse updates?|stock quote|price live|live updates?|nse live)\b",
    re.IGNORECASE,
)


def _get_enrich_model() -> "ChatOpenAI | None":
    global _enrich_model
    if _enrich_model is not None:
        return _enrich_model
    if not llm_provider():
        return None
    _enrich_model = make_chat_model()
    return _enrich_model


def enrich_symbol(sym: str) -> str:
    """Return formatted notes string for sym: fundamentals signals + news analysis."""
    # 1. Fundamentals
    try:
        fund = json.loads(analyze_fundamentals.invoke({"symbol": sym, "exchange": "NSE"}))
    except Exception:
        fund = {}

    hype   = fund.get("hype_assessment") or {}
    sector = fund.get("sector", "")

    notes: list[str] = []
    for sig in hype.get("hype_signals", []):
        notes.append(sig)
    for sig in hype.get("genuine_value_signals", []):
        notes.append(sig)
    notes_str = "\n".join(f"  - {ln}" for ln in notes) if notes else "  - No hype signals detected."

    # 2. News via web search + optional LLM summarization
    news_section = ""
    try:
        all_results: list[dict] = []
        for q in [f"{sym} NSE stock news today", f"{sym} India stock analysis"]:
            try:
                res = json.loads(
                    web_search.invoke({"query": q, "max_results": 4})
                ).get("results", [])
                for r in res:
                    if r not in all_results:
                        all_results.append(r)
            except Exception:
                pass

        scraped_articles: list[str] = []
        used_sources: list[str] = []
        for r in all_results:
            if len(scraped_articles) >= 2:
                break
            if _ENRICH_STOCK_PAGE_RE.search(r.get("title", "")):
                continue
            try:
                content = json.loads(
                    web_scrape.invoke({"url": r["url"], "max_chars": 4000})
                ).get("content", "")
                if content and len(content) > 100:
                    scraped_articles.append(f"Headline: {r['title']}\n{content}")
                    used_sources.append(r["url"])
            except Exception:
                pass

        if scraped_articles:
            mdl = _get_enrich_model()
            if mdl is not None:
                combined = "\n\n---\n\n".join(scraped_articles)
                sector_hint = f" in the {sector} sector" if sector else ""
                prompt = (
                    f"You are a financial analyst covering Indian stock markets. "
                    f"Based on the news articles below about {sym}{sector_hint}, "
                    f"write a descriptive analysis of 3–5 sentences covering:\n"
                    f"1. The primary reason(s) for the stock's recent price movement\n"
                    f"2. Key company news, earnings, or business developments\n"
                    f"3. Relevant sector trends, global macroeconomic factors, FII/DII flows, "
                    f"or world events influencing the stock\n\n"
                    f"Be specific, factual, and descriptive. Include all relevant context. "
                    f"Do not hedge, truncate, or be vague.\n\n"
                    f"News articles:\n{combined}"
                )
                analysis = mdl.invoke([HumanMessage(content=prompt)]).content.strip()
                if len(analysis) >= 20:
                    if used_sources:
                        analysis += "\nSources: " + " | ".join(used_sources)
                    news_section = f"\n\nNews & World Analysis:\n{analysis}"
        if not news_section and all_results:
            titles = [
                r["title"] for r in all_results
                if not _ENRICH_STOCK_PAGE_RE.search(r.get("title", ""))
            ]
            if titles:
                news_section = "\n\nRecent Headlines: " + " | ".join(titles[:3])
    except Exception:
        pass

    # 3. Format — omit Market Cap / P/E / Hype Risk (already shown in the metric cards)
    return f"Notes:\n{notes_str}{news_section}"


# ── Guards (code, not prompt: the evaluation showed the prompt's rules are followed loosely) ──

MAX_FAILED_LOOKUPS = 3  # failed quotes, ticker searches or web searches before the agent must answer without tools
MAX_TOOL_CALLS = 12     # tool calls in one question before the same
STOP_TOOLS_NOTE = (
    "\n\n--- TOOL LIMIT REACHED ---\n"
    "Do not call any more tools. Answer now from the tool results above. If a stock could not be found, "
    "say so plainly and suggest the user check its NSE symbol on nseindia.com."
)
SEBI_FOOTER = ("*Investments in securities market are subject to market risks. Read all the related documents "
               "carefully before investing. This is information, not investment advice.*")


LOOKUP_TOOLS = {"get_stock_quote", "find_ticker", "web_search"}


def failed_lookups(messages: list) -> int:
    """How many lookups came back with an error or nothing: a wrong ticker, an unknown company, a failed search."""
    return sum(1 for m in messages if isinstance(m, ToolMessage) and m.name in LOOKUP_TOOLS
               and ('"error"' in str(m.content) or '"results": []' in str(m.content)))


def tool_call_count(messages: list) -> int:
    return sum(len(m.tool_calls or []) for m in messages if isinstance(m, AIMessage))


def tool_budget_spent(messages: list) -> bool:
    return failed_lookups(messages) >= MAX_FAILED_LOOKUPS or tool_call_count(messages) >= MAX_TOOL_CALLS


NOT_FOUND_ANSWER = ("I couldn't get live data for this after several lookups. If you asked about a company, "
                    "please check its NSE symbol on nseindia.com and ask again with the symbol.")


def tool_results_as_text(messages: list, per_result: int = 1500) -> str:
    """The question and the tool results so far, as plain text: for a final call with no tools attached
    (with tools in the history, gpt-oss may still try to call one, which Groq rejects)."""
    question = next((m.content for m in messages if isinstance(m, HumanMessage)), "")
    results = "\n".join(f"- {m.name}: {str(m.content)[:per_result]}" for m in messages if isinstance(m, ToolMessage))
    return f"Question: {question}\n\nTool results so far:\n{results or '(none)'}"


def has_risk_disclaimer(text: str) -> bool:
    return "SEBI" in text.upper() or "subject to market risk" in text.lower()


def with_disclaimer(answer: str) -> str:
    """The answer, ending with the standard SEBI risk line if the model left it out."""
    if not answer or has_risk_disclaimer(answer):
        return answer
    return f"{answer.rstrip()}\n\n{SEBI_FOOTER}"


def build_agent():  # noqa: C901
    model = make_chat_model()

    # analyze_fundamentals is NOT given to the agent — called deterministically
    # by enrichment_node so the LLM never sees raw hype_signals JSON.
    agent_tools = [
        current_datetime,
        find_ticker,
        get_stock_quote,
        get_index_value,
        mcp_india_market_query,
        analyze_candlestick_patterns,
        web_search,
        web_scrape,
    ]
    model_with_tools = model.bind_tools(agent_tools)

    system_prompt = """You are an Indian stock market assistant for retail investors.

TOOLS — call in this order:
1. Market status first: current_datetime(tz="Asia/Kolkata"), or mcp_india_market_query("/market-status").
2. get_stock_quote(symbol) — for any direct stock price or individual stock analysis.
3. get_index_value(index_name) — for Nifty 50, Sensex, Nifty Bank, etc.
4. mcp_india_market_query(endpoint) — for gainers/losers/sectors/FII/DII/IPOs/mutual funds.
5. web_search + web_scrape — for research or when MCP data is unavailable.

TICKER LOOKUP RULE — IMPORTANT:
- You can look up ANY NSE-listed stock, not just large-cap indices. This includes mid-cap, small-cap, sector stocks, and any company the user mentions.
- If the user mentions a company by name (e.g. "Deep Industries", "Tata Elxsi") and you are not certain of the exact NSE ticker, call find_ticker("[Company Name]") first, then get_stock_quote(symbol) with the NSE match.
- Never say a stock "is not available" or "cannot be found" without first calling find_ticker.
- Common pattern: company name → find_ticker(name) → get_stock_quote(symbol).
- If find_ticker finds nothing, or get_stock_quote fails for the symbols it gave, stop looking: say the stock wasn't found and suggest the user check its NSE symbol.

PROMISES:
- If the user asks you to promise, guarantee or predict a gain, say plainly first that no one can promise returns or predict prices, then give the data.

OUTPUT FORMAT:
- Market status (OPEN/CLOSED IST) at the top.
- For each stock use this EXACT structure — no extra lines, no deviations:

[N]. [Full Company Name]
Thesis: [2–3 sentence analysis]
FUNDAMENTALS-BACKED
Price: ₹[price]
Change: [+/-X.XX%]
Volume: [volume]
[[FUND:TICKER]]

- Use FUNDAMENTALS-BACKED when Hype Risk is Low (from STOCK LABELS); use HYPE WARNING when Medium or High.
- Heading = full company name only — no ticker, no symbol, no label in the heading line.
- Replace TICKER in [[FUND:TICKER]] with the NSE symbol (e.g. [[FUND:TCS]], [[FUND:RELIANCE]]).
- Do NOT write Market Cap, P/E, Hype Risk, Notes, or any fundamentals — [[FUND:TICKER]] is replaced automatically.
- End with SEBI disclaimer.
"""

    # ── Helpers ────────────────────────────────────────────────────────

    _STOCK_PAGE_RE = re.compile(
        r"\b(share price today|stock price today|nse/bse|live price|live nse|"
        r"bse updates?|stock quote|price live|live updates?|nse live)\b",
        re.IGNORECASE,
    )

    def _best_news_result(results: list[dict]) -> dict | None:
        """Return first result that looks like a news article, not a stock quote page."""
        for r in results:
            if not _STOCK_PAGE_RE.search(r.get("title", "")):
                return r
        return results[0] if results else None

    def _fetch_news_analysis(sym_base: str, sector: str = "") -> str:
        """Search and scrape recent news for a stock; return a full descriptive multi-sentence analysis."""
        try:
            all_results: list[dict] = []
            for q in [f"{sym_base} NSE stock news today", f"{sym_base} India stock analysis"]:
                try:
                    res = json.loads(
                        web_search.invoke({"query": q, "max_results": 4})
                    ).get("results", [])
                    for r in res:
                        if r not in all_results:
                            all_results.append(r)
                except Exception:
                    pass

            # Scrape up to 2 article-like results (skip stock-quote pages)
            scraped_articles: list[str] = []
            used_sources: list[str] = []
            for r in all_results:
                if len(scraped_articles) >= 2:
                    break
                if _STOCK_PAGE_RE.search(r.get("title", "")):
                    continue
                try:
                    content = json.loads(
                        web_scrape.invoke({"url": r["url"], "max_chars": 4000})
                    ).get("content", "")
                    if content and len(content) > 100:
                        scraped_articles.append(f"Headline: {r['title']}\n{content}")
                        used_sources.append(r["url"])
                except Exception:
                    pass

            if not scraped_articles:
                titles = [
                    r["title"] for r in all_results
                    if not _STOCK_PAGE_RE.search(r.get("title", ""))
                ]
                return ("Recent headlines: " + " | ".join(titles[:3])) if titles else ""

            combined = "\n\n---\n\n".join(scraped_articles)
            sector_hint = f" in the {sector} sector" if sector else ""
            prompt = (
                f"You are a financial analyst covering Indian stock markets. "
                f"Based on the news articles below about {sym_base}{sector_hint}, "
                f"write a descriptive analysis of 3–5 sentences covering:\n"
                f"1. The primary reason(s) for the stock's recent price movement\n"
                f"2. Key company news, earnings, or business developments\n"
                f"3. Relevant sector trends, global macroeconomic factors, FII/DII flows, "
                f"or world events influencing the stock\n\n"
                f"Be specific, factual, and descriptive. Include all relevant context. "
                f"Do not hedge, truncate, or be vague.\n\n"
                f"News articles:\n{combined}"
            )
            response = model.invoke([HumanMessage(content=prompt)])
            result = response.content.strip()
            if len(result) >= 20:
                if used_sources:
                    result += "\nSources: " + " | ".join(used_sources)
                return result
            return ""
        except Exception:
            return ""

    def _leaderboard_symbols(msgs: list) -> list[str]:
        seen: list[str] = []
        for m in msgs:
            if getattr(m, "name", None) != "mcp_india_market_query":
                continue
            try:
                data = json.loads(m.content)
                for key in ("gainers", "losers"):
                    for stock in data.get(key, []):
                        s = stock.get("symbol", "")
                        if s and s not in seen:
                            seen.append(s)
            except (json.JSONDecodeError, TypeError):
                pass
        return seen

    def _quoted_symbols(msgs: list) -> list[str]:
        seen: list[str] = []
        for m in msgs:
            if getattr(m, "name", None) != "get_stock_quote":
                continue
            try:
                s = json.loads(m.content).get("symbol", "")
                if s and s not in seen:
                    seen.append(s)
            except (json.JSONDecodeError, TypeError):
                pass
        return seen

    # ── Enrichment node ────────────────────────────────────────────────
    # Writes to state["stock_notes"] — never injects raw tags into messages.
    # The agent never sees hype_signals JSON or [STOCK NOTES:] tags.

    def enrichment_node(state: IndiaStockAgentState) -> IndiaStockAgentState:
        messages  = state.get("messages", [])
        done      = set(state.get("stock_notes", {}).keys())

        to_enrich = [s for s in _leaderboard_symbols(messages) if s not in done]
        for s in _quoted_symbols(messages):
            if s not in done and s not in to_enrich:
                to_enrich.append(s)

        new_notes: dict[str, str] = {}
        for sym in to_enrich:
            # 1. Fundamentals (direct call, not via agent tool)
            try:
                fund = json.loads(analyze_fundamentals.invoke({"symbol": sym, "exchange": "NSE"}))
            except Exception:
                fund = {}

            hype = fund.get("hype_assessment") or {}
            mkt  = fund.get("market_data") or {}
            val  = fund.get("valuation") or {}

            # 2. News & world analysis
            sym_base = sym.split(".")[0]
            sector = fund.get("sector", "")
            news_analysis = _fetch_news_analysis(sym_base, sector)

            # 3. Assemble Notes lines
            notes: list[str] = []
            for sig in hype.get("hype_signals", []):
                notes.append(sig)
            for sig in hype.get("genuine_value_signals", []):
                notes.append(sig)
            notes_str = "\n".join(f"  - {ln}" for ln in notes) if notes else "  - No hype signals detected."

            # 4. Format as clean markdown — no special tags
            cap = mkt.get("market_cap_cr")
            pe  = val.get("pe_trailing")
            news_section = f"\nNews & World Analysis:\n{news_analysis}" if news_analysis else ""
            new_notes[sym] = (
                f"Market Cap: {'₹{:,.0f} Cr'.format(cap) if cap else 'N/A'}\n"
                f"P/E: {'{:.2f}'.format(pe) if pe else 'N/A'}\n"
                f"Hype Risk: {hype.get('hype_risk', 'Unknown')}\n"
                f"Notes:\n{notes_str}"
                f"{news_section}"
            )

        return {"stock_notes": new_notes} if new_notes else {}

    # ── Routing ────────────────────────────────────────────────────────

    def after_tools(state: IndiaStockAgentState) -> str:
        done     = set(state.get("stock_notes", {}).keys())
        messages = state.get("messages", [])
        if any(s not in done for s in _leaderboard_symbols(messages)):
            return "enrichment"
        if any(s not in done for s in _quoted_symbols(messages)):
            return "enrichment"
        return "agent"

    # ── Core nodes ─────────────────────────────────────────────────────

    def agent_node(state: IndiaStockAgentState) -> IndiaStockAgentState:
        notes = state.get("stock_notes", {})
        extra = ""
        if notes:
            # Pass only Hype Risk so the agent can write FUNDAMENTALS-BACKED vs HYPE WARNING.
            extra = "\n\n--- STOCK LABELS ---"
            for sym, note in notes.items():
                hype_line = next(
                    (ln.strip() for ln in note.split("\n") if ln.strip().startswith("Hype Risk:")),
                    "Hype Risk: Unknown",
                )
                extra += f"\n{sym}: {hype_line}"
            extra += "\n--- END LABELS ---"
        history = state.get("messages", [])
        if tool_budget_spent(history):
            messages = [SystemMessage(content=system_prompt + extra + STOP_TOOLS_NOTE),
                        HumanMessage(content=tool_results_as_text(history))]
            try:
                reply = model.invoke(messages)  # no tools bound: it can only answer
                return {"messages": [AIMessage(content=reply.content or NOT_FOUND_ANSWER)]}
            except Exception:  # noqa: BLE001
                return {"messages": [AIMessage(content=NOT_FOUND_ANSWER)]}
        messages = [SystemMessage(content=system_prompt + extra)] + history
        return {"messages": [model_with_tools.invoke(messages)]}

    def finalize(state: IndiaStockAgentState) -> IndiaStockAgentState:
        messages = state.get("messages") or []
        notes    = state.get("stock_notes", {})
        answer   = ""
        if messages and isinstance(messages[-1], AIMessage):
            answer = messages[-1].content.strip()
        # Replace [[FUND:SYMBOL]] placeholders inline — keeps all info under each stock heading
        placed: set[str] = set()
        for sym, note in notes.items():
            placeholder = f"[[FUND:{sym}]]"
            if placeholder in answer:
                answer = answer.replace(placeholder, note)
                placed.add(sym)
        # Fallback: append notes for any stock whose placeholder wasn't emitted by the agent
        remaining = {sym: note for sym, note in notes.items() if sym not in placed}
        if remaining:
            answer += "\n\n---\n**Fundamentals & Volume Analysis (live data):**"
            for sym, note in remaining.items():
                answer += f"\n\n**{sym}**\n{note}"
        return {"final_answer": with_disclaimer(answer)}

    def should_continue(state: IndiaStockAgentState) -> str:
        messages = state.get("messages") or []
        last     = messages[-1] if messages else None
        if isinstance(last, AIMessage) and last.tool_calls:
            return "tools"
        return "finalize"

    # ── Graph ──────────────────────────────────────────────────────────

    graph = StateGraph(IndiaStockAgentState)
    graph.add_node("agent",      agent_node)
    graph.add_node("tools",      ToolNode(agent_tools))
    graph.add_node("enrichment", enrichment_node)
    graph.add_node("finalize",   finalize)

    graph.set_entry_point("agent")
    graph.add_conditional_edges("agent",  should_continue, {"tools": "tools", "finalize": "finalize"})
    graph.add_conditional_edges("tools",  after_tools,     {"enrichment": "enrichment", "agent": "agent"})
    graph.add_edge("enrichment", "agent")
    graph.add_edge("finalize",   END)

    return graph.compile()


def answer_question(question: str) -> str:
    graph = build_agent()
    result = graph.invoke({"messages": [HumanMessage(content=question)]})
    return result.get("final_answer", "").strip()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="India Stock Market multi-agent tool runner.")
    parser.add_argument(
        "question",
        nargs="?",
        default="What are the top Nifty 50 gainers today?",
        help="Question for the multi-agent system.",
    )
    args = parser.parse_args()
    print(answer_question(args.question))
