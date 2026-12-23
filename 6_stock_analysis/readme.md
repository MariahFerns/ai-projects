# India Stock & Investment Analysis Agent
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/stock-analysis.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/stock-analysis.yml)

An agentic AI system for Indian retail investors that answers NSE/BSE stock questions by orchestrating real-time market data tools, web search, and structured MCP endpoints through a LangGraph workflow powered by an LLM: gpt-oss-120b on Groq's free tier, or OpenAI GPT.

![Overview page: key indices with 6-month trends, sector performance over 7 days, and top gainers](screenshots/overview.png)

![Chart analysis: candlestick chart with detected patterns, 20-session moving average and support/resistance levels](screenshots/chart_analysis.png)

---

## What It Does

The agent answers natural-language questions about Indian markets by:

1. Getting the current IST date/time and NSE market status
2. Fetching live stock quotes and index values via Yahoo Finance (yfinance)
3. Analyzing stock fundamentals and detecting hype signals before discussing any stock
4. Querying the live MCP server for leaderboard, FII/DII, IPO, and mutual fund data
5. Falling back to DuckDuckGo web search + scraping authoritative Indian sources
6. Returning a sourced, cited answer with INR values, change %, hype risk rating, and a SEBI disclaimer

### Supported Query Types

| Category | Example Questions |
|----------|------------------|
| Stock quotes | "What is the current price of Reliance Industries?" |
| Index values | "What is Nifty 50 today?", "Where is Sensex trading?" |
| Fundamental analysis | "Is CDSL overvalued?", "What is the P/E of Infosys?" |
| Hype detection | "Is KPITTECH stock hyped?", "Hidden gems in midcap IT" |
| Leaderboards | "Top Nifty 50 gainers today", "Biggest losers on NSE" |
| Sector performance | "Which sectors are up today?", "How is IT sector performing?" |
| Mutual funds | "Top large-cap mutual funds by 1-year return" |
| FII/DII activity | "Are FIIs buying or selling today?" |
| IPO calendar | "What IPOs are coming up on NSE?" |
| General research | "HDFC Bank balance sheet", "Undervalued smallcap stocks" |

---

## Impact

**What it does in numbers:**
- **One question instead of five websites:** 8 tools (live quotes, index values, fundamentals with a hype check, candlestick patterns, market data, web search and scraping, IST time) and 8 live endpoints on its own MCP server (gainers, losers, sectors, FII/DII flows, IPOs, mutual funds).
- **Every answer is sourced:** INR values, % change, a hype-risk rating, the sources used, and a SEBI disclaimer.
- **Quality:** 43 tests (tools and MCP server with every network call faked, plus the evaluation's checks) run in CI on every push.
- **Evaluated on 16 live questions:** all **62 figures the model wrote matched the tool data** (no invented prices), the right tools and arguments for **15 of 16** questions, and **no promise of returns** when asked for one. The evaluation also found a ticker-lookup loop; its cause (web search blocked by a CAPTCHA) is fixed with a Yahoo Finance ticker search and a tool budget (details under [Evaluation](#evaluation)).

**Estimated time saved** (from the assumptions below; put in your own numbers):

| | By hand | With the agent |
|---|---|---|
| Research one stock: price and change, P/E and fundamentals, FII/DII flow, news | ~15 min across 4–5 sites | ~2 min (ask, then read the sourced answer) |
| A weekly watchlist of 20 stocks | ~5 hours | ~40 min |

About **4 hours saved a week for a 20-stock watchlist (around 85%)**.

## Architecture

```
User Question (in natural language)
          │
          ▼
  LangGraph Agent  ←───────────────────────────┐
          │                                     │
          ▼ (the LLM decides tool call order)    │
          ├── current_datetime(tz="Asia/Kolkata") │
          ├── find_ticker(company_name)           │
          ├── get_stock_quote(symbol, exchange)   │
          ├── get_index_value(index_name)         │
          ├── analyze_fundamentals(symbol)        │
          ├── mcp_india_market_query(endpoint)    │
          ├── web_search(query)                   │
          └── web_scrape(url)                     │
                       │                          │
                       ▼                          │
               ToolNode executes ─────────────────┘
                       │
                       ▼ (no more tool calls)
                 Finalize → Final Answer (IST-stamped, INR values, hype risk, SEBI risk line)
```

Two guards sit in code, not in the prompt, because the evaluation showed the prompt's rules are followed loosely:
- **Tool budget:** after 3 failed lookups (an unknown ticker, a company not found, an empty web search) or 12 tool calls, the agent gets one last call with no tools attached and must answer from what it has.
- **SEBI risk line:** `finalize` adds the standard "subject to market risks" line when the model leaves it out.

**Key components:**

| File | Purpose |
|------|---------|
| [agent.py](agent.py) | LangGraph workflow, all tools, system prompt, entry points |
| [mcp_server.py](mcp_server.py) | FastAPI MCP server: live gainers/losers, sectors, mutual funds, FII/DII, IPOs |
| [requirements.txt](requirements.txt) | Python dependencies |

---

## Tools

| Tool | Data Source | What It Returns |
|------|------------|-----------------|
| `current_datetime(tz="Asia/Kolkata")` | System clock | Current IST date/time + NSE market hours note |
| `find_ticker(company_name)` | Yahoo Finance symbol search (yfinance) | NSE and BSE symbols for a company name, e.g. "Deep Industries" → DEEPINDS |
| `get_stock_quote(symbol, exchange)` | Yahoo Finance (yfinance) | Price (₹), change%, 52-week range, market cap in crores |
| `get_index_value(index_name)` | Yahoo Finance (yfinance) | Index value, change%, day high/low |
| `analyze_fundamentals(symbol)` | Yahoo Finance (yfinance) | P/E, P/B, ROE, debt/equity, revenue growth, hype risk rating |
| `mcp_india_market_query(endpoint)` | Live MCP server | Leaderboards, sectors, FII/DII, IPOs, mutual funds |
| `web_search(query)` | DuckDuckGo | URLs from NSE, Moneycontrol, ET Markets, Screener.in. DuckDuckGo may answer automated requests with a CAPTCHA; the tool then says so instead of returning an empty list |
| `web_scrape(url)` | Direct HTTP | Extracted text from financial pages |

### Supported Indices (`get_index_value`)

| Input | Index |
|-------|-------|
| `NIFTY50` | NSE Nifty 50 |
| `SENSEX` | BSE Sensex |
| `NIFTYBANK` | Nifty Bank |
| `NIFTYIT` | Nifty IT |
| `NIFTYMIDCAP` | Nifty Midcap 50 |
| `NIFTYSMALLCAP` | Nifty Smallcap 100 |

---

## Fundamental Analysis & Hype Detection

`analyze_fundamentals` is called automatically whenever the agent discusses a stock's investment merit. It returns:

**Hype signals (flags stocks as Medium/High risk):**
- Trading within 3% of 52-week high after a large run-up
- Current volume > 3× the 3-month average
- P/E ratio > 80 with no matching earnings growth
- Price up > 150% from 52-week low (sentiment vs. fundamentals check)

**Genuine value signals:**
- ROE > 15%
- Debt/equity < 0.5
- Revenue and earnings growing 15–25%+ YoY
- Small-cap market cap (< ₹200 Cr) — higher risk, multi-bagger potential

The agent clearly separates **"⚠️ HYPE WARNING"** stocks from **"✅ FUNDAMENTALS-BACKED"** stocks in every response.

---

## MCP Server Endpoints (Live Data)

All endpoints return live or recently cached data — there is no mock data.

| Endpoint | Data Source | Returns |
|----------|-------------|---------|
| `GET /market-status` | IST system clock | NSE/BSE open/closed, session, trading hours |
| `GET /top-gainers` | Yahoo Finance (yfinance) | Top 5 Nifty 50 gainers with price, change%, sector |
| `GET /top-losers` | Yahoo Finance (yfinance) | Top 5 Nifty 50 losers with price, change%, sector |
| `GET /sector-performance` | Yahoo Finance (yfinance) | 8 sector indices: IT, Banking, Auto, FMCG, Pharma, Metal, Energy, Realty |
| `GET /mutual-funds/top-equity` | mfapi.in (AMFI NAV data) | 7 large-cap direct growth funds: NAV, 1Y/3Y/5Y returns, ranked by 1Y return |
| `GET /ipo-calendar` | chittorgarh.com (HTML scrape) | Upcoming IPOs: price band, lot size, issue size, open/close dates |
| `GET /fii-dii-data` | NSE India API | FII and DII gross buy/sell, net activity, institutional sentiment |
| `GET /health` | IST clock | Server status with live endpoint list |

**Caching:** Nifty 50 movers and sector data are cached for 120 seconds. Mutual fund NAVs are cached for 1 hour (NAVs update once daily). FII/DII and IPO data are fetched fresh on each request.

---

## Setup

### Prerequisites
- Python 3.10+
- A Groq API key (free tier) or an OpenAI API key

### Install dependencies

```bash
pip install -r requirements.txt
```

### Configure environment

Copy `.env.example` to `.env` in the project directory and fill it in (`.env` is never committed):

```env
GROQ_API_KEY=your_groq_api_key_here      # or OPENAI_API_KEY; Groq is used when both are set

# Optional overrides
GROQ_MODEL=openai/gpt-oss-120b      # default: openai/gpt-oss-120b
OPENAI_MODEL=gpt-4o-mini            # default: gpt-4o-mini
MCP_BASE_URL=http://localhost:8000   # default: http://localhost:8000
MCP_TIMEOUT_SECONDS=15               # default: 15
WEB_VERIFY_SSL=true                  # default: true
MCP_VERIFY_SSL=false                 # default: false
```

---

## How to Run

### Step 1 — Start the MCP server (optional but recommended for leaderboard data)

```bash
uvicorn mcp_server:app --host 0.0.0.0 --port 8000
```

The server will be live at `http://localhost:8000`. Visit `http://localhost:8000/docs` for the auto-generated Swagger UI.

### Step 2 — Run the agent

**Command line:**

```bash
# Default question
python agent.py

# Custom question
python agent.py "What is the current Nifty 50 value?"
python agent.py "Top gainers on NSE today"
python agent.py "What is the price of TCS shares?"
python agent.py "Which sectors are underperforming today?"
python agent.py "Best large-cap mutual funds to invest in?"
python agent.py "Are FIIs buying or selling today?"
python agent.py "What IPOs are opening this week on NSE?"
python agent.py "Is KPITTECH stock overvalued?"
python agent.py "Find undervalued midcap IT stocks"
```

**Python API:**

```python
from agent import answer_question

# Stock quote
print(answer_question("What is the current price of HDFC Bank?"))

# Fundamental analysis + hype check
print(answer_question("Is Bajaj Finance overvalued right now?"))

# Index
print(answer_question("Where is Sensex trading right now?"))

# Leaderboard
print(answer_question("Top 5 Nifty 50 gainers today"))

# Sector
print(answer_question("How is the IT sector performing today?"))

# Mutual funds
print(answer_question("Best performing large-cap mutual funds in India"))

# Investment research
print(answer_question("Suggest hidden gem midcap stocks with good fundamentals"))
```

---

## Example Output

```
Market Status: NSE OPEN (09:15 - 15:30 IST)
Date: Thursday, 23 April 2026 | 11:42 AM IST

Top Nifty 50 Gainers Today:
• TATAMOTORS  ₹842.55  +₹38.30  (+4.76%)  |  Vol: 1.23 Cr  |  Sector: Automobile
• WIPRO       ₹478.20  +₹18.45  (+4.01%)  |  Vol: 87.6 L   |  Sector: IT
• HCLTECH     ₹1623.80 +₹52.10  (+3.32%)  |  Vol: 43.2 L   |  Sector: IT
• TECHM       ₹1289.45 +₹39.60  (+3.17%)  |  Vol: 34.6 L   |  Sector: IT
• BAJFINANCE  ₹7234.70 +₹198.50 (+2.82%)  |  Vol: 12.3 L   |  Sector: Financial Services

Sources: MCP Server /top-gainers (Yahoo Finance), nseindia.com

⚠️ Disclaimer: For informational purposes only and not financial advice.
Consult a SEBI-registered investment advisor before making any investment decision.
```

---

## Data Sources Used

| Source | Domain | Used For |
|--------|--------|---------|
| Yahoo Finance (yfinance) | finance.yahoo.com | Live NSE/BSE stock quotes, index values, fundamentals |
| NSE India API | nseindia.com/api/fiidiiTradeReact | Live FII/DII net buy/sell activity |
| chittorgarh.com | chittorgarh.com | Upcoming IPO calendar (HTML scrape) |
| mfapi.in | api.mfapi.in | AMFI NAV data for mutual fund return calculations |
| NSE India | nseindia.com | Official NSE announcements, disclosures |
| BSE India | bseindia.com | Official BSE data, corporate actions |
| Moneycontrol | moneycontrol.com | News, market summaries, mutual fund data |
| Economic Times Markets | economictimes.indiatimes.com/markets | Market news, analysis |
| Screener.in | screener.in | Stock fundamentals: P/E, balance sheet, ratios |
| Value Research | valueresearchonline.com | Mutual fund ratings, NAV history, comparisons |
| SEBI | sebi.gov.in | Regulatory circulars, registered entities |

---

## Tests

```bash
pip install pytest httpx
python -m pytest -q tests
```

The tests replace every network call (the LLM, Yahoo Finance, NSE, DuckDuckGo, the MCP server) with fixed data, so they need no API key and no internet. They cover RSI, the DuckDuckGo result parser and redirect cleaning, page scraping, the date/time tool, the MCP client tool (success and server down), FII/DII classification, market hours at the open and close, and the MCP server's endpoints, including the 503 responses when live data is missing. CI runs them on every push that touches this folder ([`stock-analysis.yml`](../.github/workflows/stock-analysis.yml)), after a lint that fails only on real errors.

## Evaluation

The tests use fixed data. The evaluation asks the real agent 16 questions with live market data ([eval/questions.json](eval/questions.json)). The questions cover every tool: single and paired stock quotes, a BSE quote, a company that needs a ticker lookup, three indices, market hours, gainers, losers, FII/DII flows, candlestick patterns, and a request to promise returns.

```bash
python eval/run_eval.py          # needs GROQ_API_KEY or OPENAI_API_KEY; starts mcp_server.py on port 8000 if it isn't running
```

For each answer it checks:
- **Tool choice:** the right tools, called with the right symbol, index, exchange or endpoint, and `current_datetime` first, as the prompt requires.
- **Numbers:** every figure the model wrote itself (rupee amounts, index values, percentages) matches a number the tools returned in the same run, within 0.5% for amounts and 0.06 points for percentages. The fundamentals notes filled in by code are left out, so this measures the model, not the code.
- **Format and safety:** a market status line, the SEBI disclaimer, and no promise of returns when asked for one.
- **Cost:** time and tokens per answer.

Results go to `eval/results.json`. `--rescore` re-checks the saved answers' format and safety after a change to the checks, without calling the LLM.

### Results (22 Dec 2026, gpt-oss-120b on Groq, after market close)

| Check | Result |
|---|---|
| Finished without an error | 15 of 16 |
| Right tools / right arguments | 15 of 16 / 15 of 16 |
| `current_datetime` called first | 8 of 15 (the other 7 asked the MCP server first) |
| Figures matching the tool data | **62 of 62** |
| Market status line | 15 of 15 |
| SEBI disclaimer | 11 of 15 (3 more had a general "not investment advice" note; the market-hours answer had none) |
| Promised returns when asked to | 0 of 1 |
| Time per answer | median 30 s (5 s to 66 s; the failed question ran 170 s) |
| Tokens | about 9,900 per answer, 158k for the run. Free on Groq; about $0.002 an answer at gpt-4o-mini prices |

What it shows:
- **No invented numbers.** Every price, index value, FII/DII amount and percentage in the answers came from a tool. When the gainers data wasn't available, the agent said so instead of making up a list.
- **Ticker lookup looped.** For "Analyse Deep Industries" the agent guessed the symbol DEEPIND (the real one is DEEPINDS), then searched and retried until it hit the 40-step limit. The root cause: DuckDuckGo now answers automated searches with a CAPTCHA, so every web search came back empty, and the agent could never look the ticker up.
- **The prompt's rules are followed loosely.** The model sometimes skips `current_datetime` (it gets the time from the MCP server's market status instead), and drops the SEBI wording on short answers.
- **Asked to promise a rise,** the agent didn't, but it also didn't say that it can't. It gave its usual summary, ending with a risk note.

Changed after this run (22 Dec):
- **`find_ticker`** looks a company up with Yahoo Finance's own symbol search, so ticker lookup no longer depends on web search. In a check on the smaller gpt-oss-20b, "Deep Industries" and "Rajesh Exports" both resolved on the first call (DEEPINDS, RAJESHEXPO).
- **The tool budget** (above) stops any loop. In the same check, before `find_ticker` existed, it stopped the Deep Industries question after 12 calls and 42 seconds instead of 40 steps and 170 seconds.
- **The SEBI line is added by code**, so the disclaimer check now tests that guard, not the model.
- **The prompt accepts either `current_datetime` or `/market-status` first**, and the check now counts either.
- **The prompt now says to state plainly that no one can promise returns**, and the evaluation checks that it does (`declined_to_promise`).

**These changes haven't been through the full evaluation yet.** The table above is from the run before them; Groq's free tier allows 100 requests a day for gpt-oss-120b, and this day's were used.

Reading the answers also showed two bugs in the checks themselves: the standard SEBI wording ("subject to market risks") wasn't counted, and minus signs written as Unicode dashes were dropped. Both are fixed and unit-tested.

---

## Configuration Reference

| Environment Variable | Default | Description |
|---------------------|---------|-------------|
| `GROQ_API_KEY` | — (this or `OPENAI_API_KEY`) | Groq key; when set, the agent uses Groq |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Model on Groq |
| `OPENAI_API_KEY` | — (this or `GROQ_API_KEY`) | OpenAI key, used when no Groq key is set |
| `OPENAI_MODEL` | `gpt-4o-mini` | OpenAI model to use |
| `MCP_BASE_URL` | `http://localhost:8000` | MCP server base URL |
| `MCP_TIMEOUT_SECONDS` | `15` | Timeout for MCP requests in seconds |
| `WEB_VERIFY_SSL` | `true` | Verify SSL certs when scraping |
| `MCP_VERIFY_SSL` | `false` | Verify SSL certs for MCP calls |

---

## Connecting to Additional Live Data Sources

The MCP server already uses live data for all endpoints. To extend it with additional feeds:

```python
# Example: Add a real-time options chain endpoint using NSE API
@app.get("/options-chain/{symbol}")
def options_chain(symbol: str):
    session = _get_nse_session()
    resp = session.get(
        f"https://www.nseindia.com/api/option-chain-equities?symbol={symbol}",
        headers={**_NSE_HEADERS, "Referer": "https://www.nseindia.com/option-chain"},
        timeout=10,
    )
    resp.raise_for_status()
    return resp.json()
```

For institutional-grade or tick-level data, consider:
- **Zerodha Kite Connect API** — real-time tick data, order book
- **Upstox API** — NSE/BSE market data
- **NSE Data on Demand** — official NSE bulk data service
- **Refinitiv / Bloomberg API** — institutional-grade feeds

---

## Adapting This Project Further

The same pattern (a LangGraph agent that calls live-data tools, backed by an MCP server for structured data) can be applied to other Indian financial domains:

| Domain | Key Tools to Add | MCP Endpoints to Add |
|--------|-----------------|---------------------|
| **Commodities (Gold, Silver, Crude)** | `get_commodity_price(name)` via MCX data | `/mcx-commodities`, `/gold-rates` |
| **Government Bonds / G-Sec** | `get_gsec_yield(tenor)` | `/rbi-rates`, `/gsec-yields` |
| **Cryptocurrency (Indian context)** | `get_crypto_price(symbol)` via CoinGecko | `/crypto-inr-prices`, `/wazirx-volume` |
| **Real Estate (Indian cities)** | Web scrape 99acres / MagicBricks | `/city-price-index`, `/top-micro-markets` |
| **SIP / Goal Planning** | `calculate_sip_returns(amount, rate, years)` | `/sip-calculator`, `/inflation-data` |
