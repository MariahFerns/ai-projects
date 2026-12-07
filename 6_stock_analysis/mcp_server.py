"""
India Stock Market MCP Server
All endpoints return live data:
  - /top-gainers, /top-losers, /sector-performance  → yfinance (NSE)
  - /fii-dii-data                                   → NSE India API (session-based)
  - /ipo-calendar                                   → chittorgarh.com (HTML scrape)
  - /mutual-funds/top-equity                        → mfapi.in (free public API)
  - /market-status, /health                         → IST system clock
"""

from __future__ import annotations

import contextlib
import csv
import io
import logging
import time
import re
from datetime import date, datetime, timedelta
from html.parser import HTMLParser

import pytz
import requests
import yfinance as yf
import pandas as pd
from fastapi import FastAPI, HTTPException

# yfinance uses both logging AND print() for "possibly delisted" false positives.
# Suppress the logging hierarchy; _yf_download() redirects stdout/stderr for print-based noise.
for _n in ("yfinance", "yfinance.base", "yfinance.utils", "yfinance.multi", "peewee"):
    logging.getLogger(_n).setLevel(logging.CRITICAL)


def _yf_download(*args, **kwargs) -> pd.DataFrame:
    """Wraps yf.download and silences all stdout/stderr noise (print-based warnings)."""
    _sink = io.StringIO()
    with contextlib.redirect_stdout(_sink), contextlib.redirect_stderr(_sink):
        return yf.download(*args, **kwargs)

app = FastAPI(title="India Stock Market MCP Server")

IST = pytz.timezone("Asia/Kolkata")
CACHE_TTL = 120        # seconds — real-time data (FII/DII aggregate)
WEEKLY_CACHE_TTL = 3600  # seconds — 7-day rolling data (movers, sectors)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ist_now() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST")


def _market_open() -> bool:
    now = datetime.now(IST)
    if now.weekday() >= 5:
        return False
    open_t = now.replace(hour=9, minute=15, second=0, microsecond=0)
    close_t = now.replace(hour=15, minute=30, second=0, microsecond=0)
    return open_t <= now <= close_t


# ---------------------------------------------------------------------------
# Nifty 50 constituent universe  (symbol → (full name, sector))
# ---------------------------------------------------------------------------

NIFTY50 = {
    "ADANIENT":   ("Adani Enterprises Ltd",           "Metals & Mining"),
    "ADANIPORTS": ("Adani Ports & SEZ Ltd",            "Infrastructure"),
    "APOLLOHOSP": ("Apollo Hospitals Enterprise Ltd",  "Healthcare"),
    "ASIANPAINT": ("Asian Paints Ltd",                 "Consumer Goods"),
    "AXISBANK":   ("Axis Bank Ltd",                    "Banking"),
    "BAJAJ-AUTO": ("Bajaj Auto Ltd",                   "Automobile"),
    "BAJFINANCE": ("Bajaj Finance Ltd",                "Financial Services"),
    "BAJAJFINSV": ("Bajaj Finserv Ltd",                "Financial Services"),
    "BEL":        ("Bharat Electronics Ltd",           "Defence & Aerospace"),
    "BPCL":       ("Bharat Petroleum Corp Ltd",        "Oil & Gas"),
    "BHARTIARTL": ("Bharti Airtel Ltd",                "Telecom"),
    "BRITANNIA":  ("Britannia Industries Ltd",         "FMCG"),
    "CIPLA":      ("Cipla Ltd",                        "Pharma"),
    "COALINDIA":  ("Coal India Ltd",                   "Metals & Mining"),
    "DRREDDY":    ("Dr Reddy's Laboratories Ltd",      "Pharma"),
    "EICHERMOT":  ("Eicher Motors Ltd",                "Automobile"),
    "ETERNAL":    ("Eternal Ltd",                      "Consumer Tech"),
    "GRASIM":     ("Grasim Industries Ltd",            "Cement"),
    "HCLTECH":    ("HCL Technologies Ltd",             "IT"),
    "HDFCBANK":   ("HDFC Bank Ltd",                    "Banking"),
    "HDFCLIFE":   ("HDFC Life Insurance Co Ltd",       "Insurance"),
    "HEROMOTOCO": ("Hero MotoCorp Ltd",                "Automobile"),
    "HINDALCO":   ("Hindalco Industries Ltd",          "Metals"),
    "HINDUNILVR": ("Hindustan Unilever Ltd",           "FMCG"),
    "ICICIBANK":  ("ICICI Bank Ltd",                   "Banking"),
    "ITC":        ("ITC Ltd",                          "FMCG"),
    "JIOFIN":     ("Jio Financial Services Ltd",       "Financial Services"),
    "INFY":       ("Infosys Ltd",                      "IT"),
    "JSWSTEEL":   ("JSW Steel Ltd",                    "Metals"),
    "KOTAKBANK":  ("Kotak Mahindra Bank Ltd",          "Banking"),
    "LT":         ("Larsen & Toubro Ltd",              "Infrastructure"),
    "LTIM":       ("LTIMindtree Ltd",                  "IT"),
    "MARUTI":     ("Maruti Suzuki India Ltd",           "Automobile"),
    "NTPC":       ("NTPC Ltd",                         "Power"),
    "NESTLEIND":  ("Nestle India Ltd",                 "FMCG"),
    "ONGC":       ("Oil & Natural Gas Corp Ltd",       "Oil & Gas"),
    "POWERGRID":  ("Power Grid Corp of India Ltd",     "Power"),
    "RELIANCE":   ("Reliance Industries Ltd",          "Conglomerate"),
    "SBILIFE":    ("SBI Life Insurance Co Ltd",        "Insurance"),
    "SHRIRAMFIN": ("Shriram Finance Ltd",              "Financial Services"),
    "SBIN":       ("State Bank of India",              "Banking"),
    "SUNPHARMA":  ("Sun Pharmaceutical Industries",    "Pharma"),
    "TCS":        ("Tata Consultancy Services Ltd",    "IT"),
    "TATACONSUM": ("Tata Consumer Products Ltd",       "FMCG"),
    "TATAMOTORS": ("Tata Motors Ltd",                  "Automobile"),
    "TATASTEEL":  ("Tata Steel Ltd",                   "Metals"),
    "TECHM":      ("Tech Mahindra Ltd",                "IT"),
    "TITAN":      ("Titan Company Ltd",                "Consumer Goods"),
    "TRENT":      ("Trent Ltd",                        "Retail"),
    "WIPRO":      ("Wipro Ltd",                        "IT"),
}

SECTOR_INDICES = {
    "IT":       ("NIFTY IT",          "^CNXIT"),
    "Banking":  ("NIFTY BANK",        "^NSEBANK"),
    "Fin Serv": ("NIFTY FIN SERVICE", "^CNXFINSERV"),
    "Auto":     ("NIFTY AUTO",        "^CNXAUTO"),
    "FMCG":     ("NIFTY FMCG",       "^CNXFMCG"),
    "Pharma":   ("NIFTY PHARMA",      "^CNXPHARMA"),
    "Metal":    ("NIFTY METAL",       "^CNXMETAL"),
    "Energy":   ("NIFTY ENERGY",      "^CNXENERGY"),
    "Realty":   ("NIFTY REALTY",      "^CNXREALTY"),
    "Infra":    ("NIFTY INFRA",       "^CNXINFRA"),
    "PSU Bank": ("NIFTY PSU BANK",    "^CNXPSUBANK"),
}

# Additional stocks from all major Nifty sector indices (beyond Nifty 50)
NIFTY_SECTORS_UNIVERSE: dict[str, tuple[str, str]] = {
    # IT
    "MPHASIS":    ("Mphasis Ltd",                          "IT"),
    "COFORGE":    ("Coforge Ltd",                          "IT"),
    "PERSISTENT": ("Persistent Systems Ltd",               "IT"),
    "LTTS":       ("L&T Technology Services Ltd",          "IT"),
    "KPITTECH":   ("KPIT Technologies Ltd",                "IT"),
    # Banking
    "BANKBARODA": ("Bank of Baroda",                       "Banking"),
    "INDUSINDBK": ("IndusInd Bank Ltd",                    "Banking"),
    "FEDERALBNK": ("Federal Bank Ltd",                     "Banking"),
    "IDFCFIRSTB": ("IDFC First Bank Ltd",                  "Banking"),
    "PNB":        ("Punjab National Bank",                 "Banking"),
    "CANARABANK": ("Canara Bank",                          "Banking"),
    "UNIONBANK":  ("Union Bank of India",                  "Banking"),
    "BANDHANBNK": ("Bandhan Bank Ltd",                     "Banking"),
    # Auto
    "M&M":        ("Mahindra & Mahindra Ltd",              "Automobile"),
    "TVSMOTOR":   ("TVS Motor Company Ltd",                "Automobile"),
    "ASHOKLEY":   ("Ashok Leyland Ltd",                    "Automobile"),
    "MOTHERSON":  ("Samvardhana Motherson International",  "Automobile"),
    "MRF":        ("MRF Ltd",                              "Automobile"),
    "APOLLOTYRE": ("Apollo Tyres Ltd",                     "Automobile"),
    "BALKRISIND": ("Balkrishna Industries Ltd",            "Automobile"),
    "EXIDEIND":   ("Exide Industries Ltd",                 "Automobile"),
    "CEATLTD":    ("CEAT Ltd",                             "Automobile"),
    # FMCG
    "DABUR":      ("Dabur India Ltd",                      "FMCG"),
    "GODREJCP":   ("Godrej Consumer Products Ltd",         "FMCG"),
    "MARICO":     ("Marico Ltd",                           "FMCG"),
    "COLPAL":     ("Colgate-Palmolive (India) Ltd",        "FMCG"),
    "UBL":        ("United Breweries Ltd",                 "FMCG"),
    "EMAMILTD":   ("Emami Ltd",                            "FMCG"),
    "VBL":        ("Varun Beverages Ltd",                  "FMCG"),
    "RADICO":     ("Radico Khaitan Ltd",                   "FMCG"),
    # Pharma
    "DIVISLAB":   ("Divi's Laboratories Ltd",              "Pharma"),
    "LUPIN":      ("Lupin Ltd",                            "Pharma"),
    "AUROPHARMA": ("Aurobindo Pharma Ltd",                 "Pharma"),
    "BIOCON":     ("Biocon Ltd",                           "Pharma"),
    "TORNTPHARM": ("Torrent Pharmaceuticals Ltd",          "Pharma"),
    "ABBOTINDIA": ("Abbott India Ltd",                     "Pharma"),
    "IPCALAB":    ("IPCA Laboratories Ltd",                "Pharma"),
    "LAURUSLABS": ("Laurus Labs Ltd",                      "Pharma"),
    "ALKEM":      ("Alkem Laboratories Ltd",               "Pharma"),
    "GLENMARK":   ("Glenmark Pharmaceuticals Ltd",         "Pharma"),
    # Metals
    "VEDL":       ("Vedanta Ltd",                          "Metals"),
    "NMDC":       ("NMDC Ltd",                             "Metals"),
    "SAIL":       ("Steel Authority of India Ltd",         "Metals"),
    "JINDALSTEL": ("Jindal Steel & Power Ltd",             "Metals"),
    "NATIONALUM": ("National Aluminium Company Ltd",       "Metals"),
    "HINDCOPPER": ("Hindustan Copper Ltd",                 "Metals"),
    "APLAPOLLO":  ("APL Apollo Tubes Ltd",                 "Metals"),
    # Oil & Gas / Power
    "IOC":        ("Indian Oil Corporation Ltd",           "Oil & Gas"),
    "GAIL":       ("GAIL (India) Ltd",                     "Oil & Gas"),
    "PETRONET":   ("Petronet LNG Ltd",                     "Oil & Gas"),
    "OIL":        ("Oil India Ltd",                        "Oil & Gas"),
    "ADANIGREEN": ("Adani Green Energy Ltd",               "Power"),
    "TATAPOWER":  ("Tata Power Company Ltd",               "Power"),
    "CESC":       ("CESC Ltd",                             "Power"),
    "TORNTPOWER": ("Torrent Power Ltd",                    "Power"),
    "ADANIPOWER": ("Adani Power Ltd",                      "Power"),
    "NHPC":       ("NHPC Ltd",                             "Power"),
    "SJVN":       ("SJVN Ltd",                             "Power"),
    # Realty
    "DLF":        ("DLF Ltd",                              "Realty"),
    "GODREJPROP": ("Godrej Properties Ltd",                "Realty"),
    "OBEROIRLTY": ("Oberoi Realty Ltd",                    "Realty"),
    "PRESTIGE":   ("Prestige Estates Projects Ltd",        "Realty"),
    "LODHA":      ("Macrotech Developers Ltd",             "Realty"),
    "PHOENIXLTD": ("Phoenix Mills Ltd",                    "Realty"),
    "BRIGADE":    ("Brigade Enterprises Ltd",              "Realty"),
    "SOBHA":      ("Sobha Ltd",                            "Realty"),
    "MAHLIFE":    ("Mahindra Lifespace Developers Ltd",    "Realty"),
    # Financial Services / Insurance
    "CHOLAFIN":   ("Cholamandalam Investment & Finance",   "Financial Services"),
    "MUTHOOTFIN": ("Muthoot Finance Ltd",                  "Financial Services"),
    "LICHOUSING": ("LIC Housing Finance Ltd",              "Financial Services"),
    "PNBHOUSING": ("PNB Housing Finance Ltd",              "Financial Services"),
    "ICICIGI":    ("ICICI Lombard General Insurance",      "Insurance"),
    "ICICIPRULI": ("ICICI Prudential Life Insurance",      "Insurance"),
    "SBICARD":    ("SBI Cards and Payment Services",       "Financial Services"),
    "MANAPPURAM": ("Manappuram Finance Ltd",               "Financial Services"),
    "LTFH":       ("L&T Finance Ltd",                      "Financial Services"),
    "ABCAPITAL":  ("Aditya Birla Capital Ltd",             "Financial Services"),
    # Capital Goods / Infrastructure
    "SIEMENS":    ("Siemens Ltd",                          "Capital Goods"),
    "ABB":        ("ABB India Ltd",                        "Capital Goods"),
    "BHARTFORGE": ("Bharat Forge Ltd",                     "Capital Goods"),
    "CUMMINSIND": ("Cummins India Ltd",                    "Capital Goods"),
    "HAVELLS":    ("Havells India Ltd",                    "Capital Goods"),
    "POLYCAB":    ("Polycab India Ltd",                    "Capital Goods"),
    "DIXON":      ("Dixon Technologies (India) Ltd",       "Capital Goods"),
    "CGPOWER":    ("CG Power & Industrial Solutions Ltd",  "Capital Goods"),
    "THERMAX":    ("Thermax Ltd",                          "Capital Goods"),
    # Telecom
    "IDEA":       ("Vodafone Idea Ltd",                    "Telecom"),
    "TATACOMM":   ("Tata Communications Ltd",              "Telecom"),
    # Media & Entertainment
    "ZEEL":       ("Zee Entertainment Enterprises Ltd",    "Media"),
    "SUNTV":      ("Sun TV Network Ltd",                   "Media"),
    "PVRINOX":    ("PVR INOX Ltd",                         "Media"),
    # Retail / Consumer Tech
    "DMART":      ("Avenue Supermarts Ltd",                "Retail"),
    "NAUKRI":     ("Info Edge (India) Ltd",                "Consumer Tech"),
    "ZOMATO":     ("Zomato Ltd",                           "Consumer Tech"),
    "POLICYBZR":  ("PB Fintech Ltd",                       "Consumer Tech"),
    "NYKAA":      ("FSN E-Commerce Ventures Ltd",          "Consumer Tech"),
    "INDHOTEL":   ("Indian Hotels Company Ltd",            "Hospitality"),
    "JUBLFOOD":   ("Jubilant Foodworks Ltd",               "Consumer"),
    # Consumer Goods
    "PAGEIND":    ("Page Industries Ltd",                  "Consumer Goods"),
    "VOLTAS":     ("Voltas Ltd",                           "Consumer Goods"),
    "KAJARIACER": ("Kajaria Ceramics Ltd",                 "Consumer Goods"),
    # Cement
    "AMBUJACEM":  ("Ambuja Cements Ltd",                   "Cement"),
    "ACC":        ("ACC Ltd",                              "Cement"),
    "SHREECEM":   ("Shree Cement Ltd",                     "Cement"),
    "JKCEMENT":   ("JK Cement Ltd",                        "Cement"),
    # Healthcare Services
    "MAXHEALTH":  ("Max Healthcare Institute Ltd",         "Healthcare"),
    "FORTIS":     ("Fortis Healthcare Ltd",                "Healthcare"),
    "NH":         ("Narayana Hrudayalaya Ltd",             "Healthcare"),
    # Chemicals
    "PIDILITIND": ("Pidilite Industries Ltd",              "Chemicals"),
    "SRF":        ("SRF Ltd",                              "Chemicals"),
    "DEEPAKNITR": ("Deepak Nitrite Ltd",                   "Chemicals"),
    # Defence
    "HAL":        ("Hindustan Aeronautics Ltd",            "Defence"),
    "BDL":        ("Bharat Dynamics Ltd",                  "Defence"),
    "MAZDOCK":    ("Mazagon Dock Shipbuilders Ltd",        "Defence"),
}

# Combined universe: Nifty 50 + all major Nifty sector index stocks
NIFTY_ALL_SECTORS: dict[str, tuple[str, str]] = {**NIFTY50, **NIFTY_SECTORS_UNIVERSE}


# ---------------------------------------------------------------------------
# Nifty 500 universe cache — fetched once/day from NSE archives
# ---------------------------------------------------------------------------

_nifty500_cache: dict = {}
_NIFTY500_CACHE_TTL = 86400  # 24 h — composition changes monthly


def _fetch_nifty500_info() -> dict[str, tuple[str, str]]:
    """Return {symbol: (company_name, industry)} for all Nifty 500 constituents.

    Falls back to NIFTY_ALL_SECTORS if NSE archives are unreachable.
    """
    now = time.time()
    if _nifty500_cache and (now - _nifty500_cache.get("ts", 0)) < _NIFTY500_CACHE_TTL:
        return _nifty500_cache["info"]
    try:
        s = _get_nse_session()
        resp = s.get(
            "https://archives.nseindia.com/content/indices/ind_nifty500list.csv",
            timeout=15,
        )
        info: dict[str, tuple[str, str]] = {}
        for row in csv.DictReader(io.StringIO(resp.text)):
            sym      = row.get("Symbol", "").strip()
            name     = row.get("Company Name", "").strip() or sym
            industry = row.get("Industry", "").strip()
            if sym:
                info[sym] = (name, industry)
        if info:
            _nifty500_cache.update({"info": info, "ts": now})
            return info
    except Exception:
        pass
    # fallback: use static universe so the rest of the code still works
    return {sym: (name, sec) for sym, (name, sec) in NIFTY_ALL_SECTORS.items()}


# ---------------------------------------------------------------------------
# yfinance cache — shared by /top-gainers, /top-losers, /sector-performance
# ---------------------------------------------------------------------------

_movers_cache: dict = {}
_sectors_cache: dict = {}


def _fetch_movers(top_n: int = 5) -> tuple[list, list]:
    now = time.time()
    if (_movers_cache
            and (now - _movers_cache.get("ts", 0)) < WEEKLY_CACHE_TTL
            and "all_gainers" in _movers_cache):
        return _movers_cache["gainers"], _movers_cache["losers"]

    universe     = _fetch_nifty500_info()   # {sym: (name, industry)} for ~500 stocks
    symbols_ns   = [f"{s}.NS" for s in universe]
    raw = _yf_download(symbols_ns, period="7d", auto_adjust=True, progress=False)

    if raw.empty or len(raw) < 2:
        return [], []

    close = raw["Close"]
    volume = raw["Volume"]
    first_close = close.iloc[0]
    curr_close  = close.iloc[-1]
    total_vol   = volume.sum()
    change_pct  = ((curr_close - first_close) / first_close * 100).dropna()

    mkt_caps     = _batch_market_caps(symbols_ns)
    delivery_pct = _fetch_delivery_pct(list(universe.keys()))

    def _row(sym_ns: str, pct: float) -> dict | None:
        sym = sym_ns.replace(".NS", "")
        # Prefer our curated sector labels; fall back to NSE industry string
        name, sector = NIFTY_ALL_SECTORS.get(sym) or universe.get(sym, (sym, ""))
        price = curr_close.get(sym_ns)
        first = first_close.get(sym_ns)
        vol   = total_vol.get(sym_ns, 0)
        if price is None or first is None or pd.isna(price) or pd.isna(first):
            return None
        cap_cr = mkt_caps.get(sym_ns, 0)
        if cap_cr > 0 and cap_cr < 5000:
            return None
        return {
            "rank": 0,
            "symbol": sym,
            "name": name,
            "sector": sector,
            "price_inr": round(float(price), 2),
            "change_inr": round(float(price) - float(first), 2),
            "change_pct": round(float(pct), 2),
            "volume": int(vol) if not pd.isna(vol) else 0,
            "market_cap_cr": cap_cr,
            "delivery_pct": round(delivery_pct.get(sym, 0.0), 1),
        }

    # Build ALL rows sorted best→worst; store full list in cache
    all_rows: list[dict] = []
    for sym_ns, pct in change_pct.sort_values(ascending=False).items():
        r = _row(sym_ns, float(pct))
        if r:
            all_rows.append(r)

    all_gainers = [r for r in all_rows if r["change_pct"] >= 0]
    all_losers  = list(reversed([r for r in all_rows if r["change_pct"] < 0]))

    for i, r in enumerate(all_gainers, 1): r["rank"] = i
    for i, r in enumerate(all_losers,  1): r["rank"] = i

    gainers = all_gainers[:top_n]
    losers  = all_losers[:top_n]

    _movers_cache.update({
        "gainers": gainers,
        "losers": losers,
        "all_gainers": all_gainers,
        "all_losers": all_losers,
        "ts": now,
        "date": close.index[-1].strftime("%Y-%m-%d"),
    })
    return gainers, losers


def _fetch_movers_all() -> tuple[list, list]:
    """Full sorted list across all sectors — populates cache via _fetch_movers if needed."""
    _fetch_movers()
    return _movers_cache.get("all_gainers", []), _movers_cache.get("all_losers", [])


def _batch_market_caps(symbols_ns: list[str]) -> dict[str, float]:
    """Returns {sym_ns: market_cap_cr}; symbols with no data are absent from the dict."""
    result: dict[str, float] = {}
    for i in range(0, len(symbols_ns), 50):
        chunk = symbols_ns[i : i + 50]
        try:
            resp = requests.get(
                "https://query2.finance.yahoo.com/v7/finance/quote",
                params={"symbols": ",".join(chunk), "fields": "marketCap"},
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
                timeout=15,
            )
            for r in resp.json().get("quoteResponse", {}).get("result", []):
                sym = r.get("symbol", "")
                cap = r.get("marketCap")
                if sym and cap:
                    result[sym] = round(cap / 1e7, 0)  # INR → Cr
        except Exception:
            pass
    return result


def _fetch_delivery_pct(symbols: list[str]) -> dict[str, float]:
    """Returns {symbol: delivery_pct} from the latest NSE EQ bhav copy CSV."""
    today = date.today()
    for days_back in range(1, 7):
        d = today - timedelta(days=days_back)
        if d.weekday() >= 5:
            continue
        url = (
            f"https://archives.nseindia.com/products/content/"
            f"sec_bhavdata_full_{d.strftime('%d%m%Y')}.csv"
        )
        try:
            s = _get_nse_session()
            resp = s.get(url, timeout=20)
            if resp.status_code != 200:
                continue
            result: dict[str, float] = {}
            for row in csv.DictReader(io.StringIO(resp.text)):
                sym = row.get("SYMBOL", "").strip()
                if row.get("SERIES", "").strip() != "EQ":
                    continue
                try:
                    pct = float((row.get("DELV_PER", "0") or "0").strip())
                    if pct > 0:
                        result[sym] = pct
                except (ValueError, TypeError):
                    pass
            if result:
                return result
        except Exception:
            continue
    return {}


def _fetch_sectors() -> list[dict]:
    now = time.time()
    if _sectors_cache and (now - _sectors_cache.get("ts", 0)) < WEEKLY_CACHE_TTL:
        return _sectors_cache["sectors"]

    yf_syms = [v[1] for v in SECTOR_INDICES.values()]
    raw = _yf_download(yf_syms, period="7d", auto_adjust=True, progress=False)

    if raw.empty or len(raw) < 2:
        return []

    close = raw["Close"]
    first = close.iloc[0]   # earliest close in 7-day window
    curr  = close.iloc[-1]  # latest close

    rows = []
    for label, (display, sym) in SECTOR_INDICES.items():
        c, p = curr.get(sym), first.get(sym)
        if c is None or p is None or pd.isna(c) or pd.isna(p):
            continue
        pct = round((float(c) - float(p)) / float(p) * 100, 2)
        rows.append({"sector": label, "index": display, "value": round(float(c), 2),
                     "change_pct": pct, "direction": "Up" if pct >= 0 else "Down"})

    rows.sort(key=lambda x: x["change_pct"], reverse=True)
    _sectors_cache.update({"sectors": rows, "ts": now})
    return rows


# ---------------------------------------------------------------------------
# NSE session — used for FII/DII endpoint
# ---------------------------------------------------------------------------

_NSE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": "https://www.nseindia.com/",
}
_nse_session: requests.Session | None = None
_nse_session_ts: float = 0.0
_NSE_SESSION_TTL = 270  # refresh before cache expires


def _get_nse_session() -> requests.Session:
    global _nse_session, _nse_session_ts
    now = time.time()
    if _nse_session and (now - _nse_session_ts) < _NSE_SESSION_TTL:
        return _nse_session
    s = requests.Session()
    s.headers.update(_NSE_HEADERS)
    s.get("https://www.nseindia.com", timeout=10)
    _nse_session = s
    _nse_session_ts = now
    return s


def _fetch_fii_dii_live() -> dict | None:
    try:
        s = _get_nse_session()
        resp = s.get(
            "https://www.nseindia.com/api/fiidiiTradeReact",
            headers={**_NSE_HEADERS, "Referer": "https://www.nseindia.com/market-data/fii-dii-activity"},
            timeout=10,
        )
        resp.raise_for_status()
        rows = resp.json()
        result = {}
        for row in rows:
            cat = row.get("category", "").upper()
            key = "fii" if "FII" in cat or "FPI" in cat else "dii" if "DII" in cat else None
            if not key:
                continue
            net = float(row.get("netValue", 0))
            result[key] = {
                "gross_buy_cr": round(float(row.get("buyValue", 0)), 2),
                "gross_sell_cr": round(float(row.get("sellValue", 0)), 2),
                "net_activity_cr": round(net, 2),
                "direction": "Net Buyer" if net >= 0 else "Net Seller",
                "date": row.get("date", ""),
            }
        return result if result else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# NSE bulk/block deal scraper — FII/DII individual stock activity (weekly)
# ---------------------------------------------------------------------------

_fii_stocks_cache: dict = {}

_FII_KEYWORDS = [
    "FII", " FPI", "FOREIGN", "GOLDMAN SACHS", "MORGAN STANLEY", "NOMURA",
    "MERRILL LYNCH", "JP MORGAN", "JPMORGAN", "BARCLAYS", "FIDELITY",
    "BLACKROCK", "DEUTSCHE", "SOCIETE GENERALE", "BNP PARIBAS", "CITIGROUP",
    "HSBC", "VANGUARD", "ABERDEEN", "INVESCO", "TEMPLETON", "FRANKLIN",
    "MACQUARIE", "GOVERNMENT OF SINGAPORE", "CLSA", "CREDIT SUISSE",
    "UBS SECURITIES", "MAURITIUS", "CAYMAN", "SINGAPORE PTE",
]

_DII_KEYWORDS = [
    "MUTUAL FUND", " MF ", "LIC OF INDIA", "LIFE INSURANCE CORPORATION",
    "ICICI PRUDENTIAL", "HDFC ASSET", "SBI MUTUAL", "KOTAK MAHINDRA ASSET",
    "AXIS ASSET", "NIPPON INDIA MF", "TATA MUTUAL", "FRANKLIN TEMPLETON INDIA",
    "SUNDARAM MUTUAL", "MIRAE ASSET", "MOTILAL OSWAL MUTUAL", "UTI ASSET",
    "ADITYA BIRLA MUTUAL", "DSP MUTUAL", "EDELWEISS MUTUAL", "IDFC MUTUAL",
    "NATIONAL INSURANCE", "NEW INDIA ASSURANCE", "GIC OF INDIA",
    "PENSION FUND", "NPS TRUST", "GENERAL INSURANCE",
]


def _is_fii(client_name: str) -> bool:
    cu = client_name.upper()
    return any(kw.upper() in cu for kw in _FII_KEYWORDS)


def _is_dii(client_name: str) -> bool:
    cu = client_name.upper()
    return any(kw.upper() in cu for kw in _DII_KEYWORDS)


def _get_field(rec: dict, *keys: str, default: str = "") -> str:
    for k in keys:
        v = rec.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return default


def _get_num(rec: dict, *keys: str) -> float:
    for k in keys:
        v = rec.get(k)
        if v is not None and str(v).strip():
            try:
                return float(str(v).replace(",", ""))
            except (ValueError, TypeError):
                pass
    return 0.0


def _fetch_fii_dii_stocks_weekly() -> dict | None:
    now = time.time()
    if _fii_stocks_cache and (now - _fii_stocks_cache.get("ts", 0)) < WEEKLY_CACHE_TTL:
        return _fii_stocks_cache.get("data")

    try:
        s = _get_nse_session()
        fii_buys: dict[str, dict] = {}
        dii_buys: dict[str, dict] = {}

        _now = datetime.now(IST)
        _to  = _now.strftime("%d-%m-%Y")
        _frm = (_now - timedelta(days=30)).strftime("%d-%m-%Y")  # 30-day window

        # ── Source 1: NSE bulk/block deal JSON API (date-ranged + today-only) ──
        endpoints = [
            (f"https://www.nseindia.com/api/bulk-deals?from={_frm}&to={_to}",
             "https://www.nseindia.com/market-data/bulk-deals"),
            ("https://www.nseindia.com/api/bulk-deals",
             "https://www.nseindia.com/market-data/bulk-deals"),
            (f"https://www.nseindia.com/api/block-deal?from={_frm}&to={_to}",
             "https://www.nseindia.com/market-data/block-deals"),
            ("https://www.nseindia.com/api/block-deal",
             "https://www.nseindia.com/market-data/block-deals"),
        ]

        for endpoint, referer in endpoints:
            try:
                resp = s.get(
                    endpoint,
                    headers={**_NSE_HEADERS, "Referer": referer},
                    timeout=10,
                )
                if resp.status_code != 200:
                    continue
                payload = resp.json()
                records = payload if isinstance(payload, list) else payload.get("data", [])
                if not isinstance(records, list) or not records:
                    continue

                for rec in records:
                    symbol = _get_field(rec, "symbol", "Symbol", "SYMBOL").upper()
                    client = _get_field(rec, "clientName", "client_name", "clntName",
                                        "CLIENTNAME", "Client Name")
                    bs     = _get_field(rec, "buySell", "buy_sell", "BS",
                                        "BUY_SELL").upper()
                    qty    = _get_num(rec, "quantityTraded", "qty", "quantity",
                                      "QTY", "Quantity Traded")
                    price  = _get_num(rec, "tradePrice", "price", "trade_price",
                                      "PRICE", "AVG_PRICE", "Wt Avg Price")

                    # NSE uses "B" for buy; also handle plain "BUY"
                    if not symbol or not client or bs not in {"B", "BUY"} or qty <= 0:
                        continue

                    value  = qty * price
                    bucket = fii_buys if _is_fii(client) else (
                             dii_buys if _is_dii(client) else None)
                    if bucket is None:
                        continue
                    if symbol not in bucket:
                        bucket[symbol] = {"value": 0.0, "qty": 0.0}
                    bucket[symbol]["value"] += value
                    bucket[symbol]["qty"]   += qty

            except Exception:
                continue

        # ── Source 2: NSE bulk-deals CSV archive (more reliable than JSON) ──
        _csv_urls = [
            "https://archives.nseindia.com/content/equities/bulk.csv",
        ]
        for csv_url in _csv_urls:
            try:
                resp = requests.get(
                    csv_url,
                    headers={"User-Agent": _NSE_HEADERS["User-Agent"]},
                    timeout=15,
                )
                if resp.status_code != 200:
                    continue
                text = resp.content.decode("utf-8", errors="replace")
                reader = csv.DictReader(io.StringIO(text))
                for row in reader:
                    # CSV columns: Date, Symbol, Security Name, Client Name,
                    #              Buy / Sell, Qty Traded, Wt. Avg. Price, Remarks
                    symbol = (row.get("Symbol") or row.get("SYMBOL") or "").upper().strip()
                    client = (row.get("Client Name") or row.get("CLIENT NAME") or "").strip()
                    bs     = (row.get("Buy / Sell") or row.get("BUY / SELL") or "").upper().strip()
                    try:
                        qty = float((row.get("Qty Traded") or row.get("QTY TRADED") or "0")
                                    .replace(",", ""))
                    except (ValueError, TypeError):
                        qty = 0.0
                    try:
                        price = float((row.get("Wt. Avg. Price") or row.get("WT. AVG. PRICE")
                                       or "0").replace(",", ""))
                    except (ValueError, TypeError):
                        price = 0.0

                    if not symbol or not client or bs not in {"BUY", "B"} or qty <= 0:
                        continue

                    value  = qty * price
                    bucket = fii_buys if _is_fii(client) else (
                             dii_buys if _is_dii(client) else None)
                    if bucket is None:
                        continue
                    if symbol not in bucket:
                        bucket[symbol] = {"value": 0.0, "qty": 0.0}
                    bucket[symbol]["value"] += value
                    bucket[symbol]["qty"]   += qty
            except Exception:
                continue

        def _to_list(buys: dict, category: str) -> list:
            rows = []
            for sym, d in buys.items():
                name = NIFTY_ALL_SECTORS.get(sym, (sym, ""))[0]
                rows.append({
                    "symbol": sym,
                    "name": name,
                    "value_cr": round(d["value"] / 1e7, 2),
                    "qty": int(d["qty"]),
                    "category": category,
                })
            rows.sort(key=lambda x: x["value_cr"], reverse=True)
            return rows[:10]

        result = {
            "fii_top_stocks": _to_list(fii_buys, "FII"),
            "dii_top_stocks": _to_list(dii_buys, "DII"),
            "as_of": _ist_now(),
        }
        _fii_stocks_cache.update({"data": result, "ts": now})
        return result

    except Exception:
        return None


# ---------------------------------------------------------------------------
# chittorgarh.com IPO scraper
# ---------------------------------------------------------------------------

class _TableParser(HTMLParser):
    """Generic HTML table → list[list[str]] parser."""
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._in_table = self._in_row = self._in_cell = False
        self._current_table: list[list[str]] = []
        self._current_row: list[str] = []
        self._cell_text: list[str] = []

    def handle_starttag(self, tag, _attrs):
        if tag == "table":
            self._in_table = True
            self._current_table = []
        elif tag in ("tr",) and self._in_table:
            self._in_row = True
            self._current_row = []
        elif tag in ("td", "th") and self._in_row:
            self._in_cell = True
            self._cell_text = []

    def handle_endtag(self, tag):
        if tag == "table":
            if self._current_table:
                self.tables.append(self._current_table)
            self._in_table = False
        elif tag == "tr" and self._in_row:
            if self._current_row:
                self._current_table.append(self._current_row)
            self._in_row = False
        elif tag in ("td", "th") and self._in_cell:
            self._current_row.append(" ".join(self._cell_text).strip())
            self._in_cell = False

    def handle_data(self, data):
        if self._in_cell:
            self._cell_text.append(data.strip())


def _fetch_ipo_calendar_live() -> dict | None:
    try:
        resp = requests.get(
            "https://www.chittorgarh.com/report/upcoming-ipo-in-india/83/",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15,
        )
        resp.raise_for_status()
        parser = _TableParser()
        parser.feed(resp.text)

        if not parser.tables:
            return None

        table = parser.tables[0]
        if len(table) < 2:
            return None

        headers = [h.lower().strip() for h in table[0]]

        def _col(row, *keywords):
            for kw in keywords:
                for i, h in enumerate(headers):
                    if kw in h and i < len(row):
                        return row[i]
            return ""

        upcoming = []
        for row in table[1:]:
            company = _col(row, "company", "ipo")
            open_d = _col(row, "open")
            close_d = _col(row, "close")
            price = _col(row, "price", "band")
            size = _col(row, "size", "issue")
            lot = _col(row, "lot")
            if not company or company.lower() in ("company", ""):
                continue
            upcoming.append({
                "company": re.sub(r"\s+", " ", company),
                "exchange": "NSE/BSE",
                "open_date": open_d,
                "close_date": close_d,
                "price_band_inr": price,
                "issue_size_cr": size,
                "lot_size": lot,
            })
        return {"upcoming_ipos": upcoming[:10]}
    except Exception:
        return None


# ---------------------------------------------------------------------------
# mfapi.in — free mutual fund NAV API
# AMFI scheme codes for popular large-cap direct growth funds
# ---------------------------------------------------------------------------

MF_SCHEMES = [
    {"code": 119551, "name": "Mirae Asset Large Cap Fund - Direct Growth",        "amc": "Mirae Asset"},
    {"code": 120503, "name": "Axis Bluechip Fund - Direct Growth",                 "amc": "Axis MF"},
    {"code": 100016, "name": "HDFC Top 100 Fund - Direct Growth",                  "amc": "HDFC MF"},
    {"code": 119598, "name": "SBI Bluechip Fund - Direct Growth",                  "amc": "SBI MF"},
    {"code": 120465, "name": "Kotak Bluechip Fund - Direct Growth",                "amc": "Kotak MF"},
    {"code": 118834, "name": "ICICI Pru Bluechip Fund - Direct Growth",            "amc": "ICICI Prudential"},
    {"code": 119775, "name": "Nippon India Large Cap Fund - Direct Growth",         "amc": "Nippon India MF"},
]
_MF_CACHE: dict = {}
_MF_CACHE_TTL = 3600  # NAVs update once daily, cache for 1 hour


def _fetch_fund_return(scheme_code: int) -> dict | None:
    try:
        resp = requests.get(f"https://api.mfapi.in/mf/{scheme_code}", timeout=10)
        resp.raise_for_status()
        data = resp.json()
        navs = data.get("data", [])
        if not navs:
            return None
        current_nav = float(navs[0]["nav"])
        nav_1y = float(navs[252]["nav"]) if len(navs) > 252 else None
        nav_3y = float(navs[756]["nav"]) if len(navs) > 756 else None
        nav_5y = float(navs[1260]["nav"]) if len(navs) > 1260 else None
        return {
            "nav_inr": round(current_nav, 4),
            "nav_date": navs[0]["date"],
            "return_1y_pct": round((current_nav - nav_1y) / nav_1y * 100, 2) if nav_1y else None,
            "return_3y_pct": round((current_nav - nav_3y) / nav_3y * 100, 2) if nav_3y else None,
            "return_5y_pct": round((current_nav - nav_5y) / nav_5y * 100, 2) if nav_5y else None,
        }
    except Exception:
        return None


def _fetch_top_mf() -> list[dict]:
    now = time.time()
    if _MF_CACHE and (now - _MF_CACHE.get("ts", 0)) < _MF_CACHE_TTL:
        return _MF_CACHE["funds"]

    results = []
    for scheme in MF_SCHEMES:
        returns = _fetch_fund_return(scheme["code"])
        if not returns:
            continue
        results.append({**scheme, **returns})

    # rank by 1Y return descending
    results.sort(key=lambda x: x.get("return_1y_pct") or -999, reverse=True)
    for i, r in enumerate(results, 1):
        r["rank"] = i

    _MF_CACHE.update({"funds": results, "ts": now})
    return results


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/market-status")
def market_status():
    now = datetime.now(IST)
    is_open = _market_open()
    pre = (not is_open) and now.weekday() < 5 and now.hour == 9 and now.minute < 15
    return {
        "as_of": _ist_now(),
        "nse_open": is_open,
        "bse_open": is_open,
        "session": "Regular Trading" if is_open else ("Pre-Market" if pre else "Closed"),
        "trading_hours_ist": "09:15 - 15:30 (Mon-Fri)",
        "pre_market_ist": "09:00 - 09:15 (Mon-Fri)",
        "settlement": "T+1 rolling settlement",
        "currency": "INR",
    }


@app.get("/top-gainers")
def top_gainers():
    gainers, _ = _fetch_movers(top_n=5)
    if not gainers:
        raise HTTPException(503, "Could not fetch live data from Yahoo Finance. Retry in a moment.")
    return {
        "as_of": _ist_now(),
        "exchange": "NSE",
        "index": "NIFTY 50",
        "data_source": "Yahoo Finance — up to 15 min delay during market hours",
        "gainers": gainers,
    }


@app.get("/top-losers")
def top_losers():
    _, losers = _fetch_movers(top_n=5)
    if not losers:
        raise HTTPException(503, "Could not fetch live data from Yahoo Finance. Retry in a moment.")
    return {
        "as_of": _ist_now(),
        "exchange": "NSE",
        "index": "NIFTY 50",
        "data_source": "Yahoo Finance — up to 15 min delay during market hours",
        "losers": losers,
    }


@app.get("/sector-performance")
def sector_performance():
    sectors = _fetch_sectors()
    if not sectors:
        raise HTTPException(503, "Could not fetch sector data from Yahoo Finance.")
    return {
        "as_of": _ist_now(),
        "exchange": "NSE",
        "data_source": "Yahoo Finance — NSE sector indices",
        "sectors": sectors,
        "note": "Sorted by % change descending. Positive = sector is up today.",
    }


@app.get("/fii-dii-data")
def fii_dii_data():
    live = _fetch_fii_dii_live()
    if not live:
        raise HTTPException(503, "Could not fetch FII/DII data from NSE India. The NSE session may need refresh — retry.")
    fii = live.get("fii", {})
    dii = live.get("dii", {})
    net_fii = fii.get("net_activity_cr", 0)
    net_dii = dii.get("net_activity_cr", 0)
    implication = (
        "FII and DII are both buying — strong institutional support." if net_fii > 0 and net_dii > 0
        else "FII selling offset by DII buying — domestic institutions providing support." if net_fii < 0 and net_dii > 0
        else "FII buying but DII selling — foreign inflows offset by domestic profit-booking." if net_fii > 0 and net_dii < 0
        else "Both FII and DII selling — broad institutional caution today."
    )
    return {
        "as_of": _ist_now(),
        "data_source": "NSE India — nseindia.com/api/fiidiiTradeReact",
        "fii": {"full_name": "Foreign Institutional Investors / FPI", **fii},
        "dii": {"full_name": "Domestic Institutional Investors (MFs, Insurance, Banks)", **dii},
        "retail_context": implication,
    }


@app.get("/ipo-calendar")
def ipo_calendar():
    data = _fetch_ipo_calendar_live()
    if not data:
        raise HTTPException(503, "Could not fetch IPO calendar from chittorgarh.com.")
    return {
        "as_of": str(date.today()),
        "data_source": "chittorgarh.com/report/upcoming-ipo-in-india/83/",
        "note": "Apply via UPI/ASBA through your bank or broker. Allotment T+6, listing T+7.",
        **data,
    }


@app.get("/mutual-funds/top-equity")
def top_equity_funds():
    funds = _fetch_top_mf()
    if not funds:
        raise HTTPException(503, "Could not fetch mutual fund data from mfapi.in.")
    return {
        "as_of": str(date.today()),
        "sebi_category": "Equity — Large Cap (Direct Growth)",
        "ranked_by": "1Y Return (%)",
        "data_source": "mfapi.in — AMFI NAV data",
        "funds": funds,
        "disclaimer": (
            "Past returns are not indicative of future performance. "
            "NAV in INR. Not financial advice."
        ),
    }


@app.get("/health")
def health():
    return {
        "status": "ok",
        "server": "India Stock Market MCP Server",
        "live_endpoints": [
            "/market-status (IST clock)",
            "/top-gainers (yfinance)",
            "/top-losers (yfinance)",
            "/sector-performance (yfinance)",
            "/fii-dii-data (NSE India API)",
            "/ipo-calendar (chittorgarh.com scrape)",
            "/mutual-funds/top-equity (mfapi.in)",
        ],
        "as_of": _ist_now(),
    }
