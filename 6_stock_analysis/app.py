"""
India Market Intelligence — Streamlit Application
Run: streamlit run app.py
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import yfinance as yf
from dotenv import load_dotenv

load_dotenv()

# ── Page config (must be first Streamlit call) ────────────────────────────────
st.set_page_config(
    page_title="India Market Intelligence",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# ── Optional module imports ───────────────────────────────────────────────────
try:
    from mcp_server import (
        _fetch_movers, _fetch_movers_all, _fetch_sectors, _fetch_fii_dii_live,
        _fetch_ipo_calendar_live, _fetch_top_mf, _market_open, _ist_now,
        _fetch_fii_dii_stocks_weekly,
    )
    MCP_OK = True
except Exception:
    MCP_OK = False

try:
    from agent import analyze_fundamentals, answer_question, enrich_symbol, llm_provider
    AGENT_OK = llm_provider() is not None
except Exception:
    AGENT_OK = False
    enrich_symbol = None  # type: ignore

from candlestick_app import (
    fetch_data, detect_patterns, compute_support_resistance,
    detect_trend, plot_chart, build_summary, build_outlook,
    NIFTY50_SYMBOLS,
)

# ── Theme constants ───────────────────────────────────────────────────────────
BG      = "#f8fafc"
CARD    = "#ffffff"
SIDE    = "#f1f5f9"
ACCENT  = "#0ea5e9"
BULL    = "#10b981"
BEAR    = "#ef4444"
AMBER   = "#f59e0b"
TEXT    = "#0f172a"
MUTED   = "#64748b"
BORDER  = "#e2e8f0"


# Maps sector-chart labels → stock-level sector values in NIFTY_ALL_SECTORS
_SECTOR_FILTER_MAP: dict[str, set[str]] = {
    "IT":       {"IT"},
    "Banking":  {"Banking"},
    "Fin Serv": {"Financial Services", "Insurance"},
    "Auto":     {"Automobile"},
    "FMCG":     {"FMCG", "Consumer"},
    "Pharma":   {"Pharma", "Healthcare"},
    "Metal":    {"Metals", "Metals & Mining"},
    "Energy":   {"Oil & Gas", "Power", "Conglomerate"},
    "Realty":   {"Realty"},
    "Infra":    {"Capital Goods", "Defence", "Infrastructure"},
    "PSU Bank": {"Banking"},
}


# ══════════════════════════════════════════════════════════════════════════════
# CSS
# ══════════════════════════════════════════════════════════════════════════════

def _inject_css() -> None:
    st.markdown(f"""
    <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap');

    html, body, [data-testid="stAppViewContainer"] {{
        background: {BG};
        color: {TEXT};
        font-family: 'Inter', 'Segoe UI', system-ui, sans-serif;
    }}
    [data-testid="stSidebar"] {{
        background: {SIDE} !important;
        border-right: 1px solid {BORDER};
    }}
    [data-testid="stHeader"] {{ background: {BG}; border-bottom: 1px solid {BORDER}; }}
    section[data-testid="stMain"] {{ background: {BG}; }}
    [data-testid="block-container"] {{ padding-top: 1.5rem; padding-bottom: 2rem; }}

    /* Cards */
    .card {{
        background: {CARD};
        border-radius: 12px;
        padding: 18px 22px;
        border: 1px solid {BORDER};
        margin-bottom: 14px;
        transition: border-color .2s, box-shadow .2s;
    }}
    .card:hover {{ border-color: #cbd5e1; box-shadow: 0 2px 8px rgba(0,0,0,.06); }}
    .card-bull    {{ border-left: 3px solid {BULL}; }}
    .card-bear    {{ border-left: 3px solid {BEAR}; }}
    .card-neutral {{ border-left: 3px solid {AMBER}; }}
    .card-accent  {{ border-left: 3px solid {ACCENT}; }}

    /* Badges */
    .badge {{
        display: inline-block;
        padding: 3px 11px;
        border-radius: 20px;
        font-size: 11px;
        font-weight: 700;
        letter-spacing: .6px;
        text-transform: uppercase;
    }}
    .b-bull    {{ background: rgba(16,185,129,.12); color:{BULL}; border:1px solid {BULL}; }}
    .b-bear    {{ background: rgba(239,68,68,.12);  color:{BEAR}; border:1px solid {BEAR}; }}
    .b-neutral {{ background: rgba(245,158,11,.12); color:{AMBER}; border:1px solid {AMBER}; }}
    .b-open    {{ background: #d1fae5; color:#065f46; border:1px solid #6ee7b7; }}
    .b-closed  {{ background: #fee2e2; color:#991b1b; border:1px solid #fca5a5; }}
    .b-accent  {{ background: rgba(14,165,233,.12); color:{ACCENT}; border:1px solid rgba(14,165,233,.4); }}

    /* Section heading */
    .sec-head {{
        font-size: 17px; font-weight: 700; color: {TEXT};
        margin: 24px 0 12px; padding-bottom: 8px;
        border-bottom: 2px solid {BORDER};
        display: flex; align-items: center; gap: 8px;
    }}

    /* Stock row */
    .srow {{
        display: flex; justify-content: space-between; align-items: center;
        padding: 12px 18px; background: {CARD}; border-radius: 10px;
        border: 1px solid {BORDER}; margin-bottom: 8px;
        transition: border-color .2s, box-shadow .2s;
    }}
    .srow:hover {{ border-color: {ACCENT}; box-shadow: 0 2px 8px rgba(14,165,233,.12); }}

    /* Status bar */
    .status-bar {{
        background: {CARD}; border: 1px solid {BORDER};
        border-radius: 10px; padding: 10px 20px;
        display: flex; align-items: center; gap: 18px;
        margin-bottom: 20px; font-size: 13px; color: {MUTED};
        box-shadow: 0 1px 4px rgba(0,0,0,.04);
    }}

    /* Metrics */
    [data-testid="stMetricValue"] {{
        font-size: 1.35rem !important; font-weight: 700 !important; color: {TEXT} !important;
    }}
    [data-testid="metric-container"] {{
        background: {CARD}; border-radius: 10px;
        padding: 14px 18px !important; border: 1px solid {BORDER};
        box-shadow: 0 1px 3px rgba(0,0,0,.04);
    }}
    [data-testid="stMetricDelta"] svg {{ display: none; }}

    /* Sidebar nav */
    /* The "nav" label is already hidden by label_visibility="collapsed".
       Match options by role, not by nesting, which changes between Streamlit versions. */
    [data-testid="stSidebar"] [role="radiogroup"] {{ gap: 4px; }}
    [data-testid="stSidebar"] [role="radiogroup"] label {{
        background: transparent; color: {MUTED};
        border: 1px solid transparent; border-radius: 8px;
        padding: 9px 14px; font-size: 14px; font-weight: 500;
        cursor: pointer; width: 100%; display: flex; align-items: center; gap: 8px;
        transition: all .15s;
    }}
    [data-testid="stSidebar"] [role="radiogroup"] label:hover {{
        background: #e0f2fe; color: {TEXT}; border-color: {BORDER};
    }}
    [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {{
        background: linear-gradient(90deg, rgba(14,165,233,.12), transparent);
        color: {ACCENT}; border-color: rgba(14,165,233,.4);
    }}

    /* Chat */
    [data-testid="stChatMessage"] {{
        background: {CARD}; border-radius: 12px; border: 1px solid {BORDER};
        margin-bottom: 8px; box-shadow: 0 1px 3px rgba(0,0,0,.04);
    }}

    /* Expander */
    [data-testid="stExpander"] {{
        background: {CARD}; border: 1px solid {BORDER}; border-radius: 10px;
        margin-bottom: 8px;
    }}
    [data-testid="stExpander"]:hover {{ border-color: #cbd5e1; }}

    /* Tabs */
    [data-testid="stTabs"] [data-testid="stTabBar"] button {{
        color: {MUTED}; font-weight: 600;
    }}
    [data-testid="stTabs"] [data-testid="stTabBar"] button[aria-selected="true"] {{
        color: {ACCENT}; border-bottom: 2px solid {ACCENT};
    }}

    /* Inputs */
    [data-testid="stTextInput"] input, [data-testid="stSelectbox"] select {{
        background: {CARD}; border: 1px solid {BORDER}; color: {TEXT};
        border-radius: 8px;
    }}

    /* Divider */
    hr {{ border-color: {BORDER}; margin: 16px 0; }}

    /* Scrollbar */
    ::-webkit-scrollbar {{ width: 5px; height: 5px; }}
    ::-webkit-scrollbar-track {{ background: {BG}; }}
    ::-webkit-scrollbar-thumb {{ background: #cbd5e1; border-radius: 3px; }}
    ::-webkit-scrollbar-thumb:hover {{ background: {MUTED}; }}

    /* Hide Streamlit chrome */
    #MainMenu, footer, [data-testid="stToolbar"] {{ visibility: hidden; height: 0; }}
    </style>
    """, unsafe_allow_html=True)


# ══════════════════════════════════════════════════════════════════════════════
# UI helpers
# ══════════════════════════════════════════════════════════════════════════════

def sec(title: str, icon: str = "") -> None:
    st.markdown(f'<div class="sec-head">{icon} {title}</div>', unsafe_allow_html=True)

def card(html: str, variant: str = "accent") -> None:
    st.markdown(f'<div class="card card-{variant}">{html}</div>', unsafe_allow_html=True)

def badge(text: str, cls: str = "neutral") -> str:
    return f'<span class="badge b-{cls}">{text}</span>'

def pct_color(v: float) -> str:
    return BULL if v >= 0 else BEAR

def fmt_pct(v: float) -> str:
    return f"{'+' if v >= 0 else ''}{v:.2f}%"

def fmt_cr(v: float | None) -> str:
    if v is None:
        return "—"
    if v >= 1_00_000:
        return f"₹{v/1_00_000:.2f}L Cr"
    if v >= 1_000:
        return f"₹{v/1_000:.1f}K Cr"
    return f"₹{v:,.0f} Cr"

def stock_row(sym: str, name: str, price: float, chg_pct: float,
              detail_l: str = "", detail_r: str = "") -> None:
    col = pct_color(chg_pct)
    st.markdown(
        f'<div class="srow">'
        f'  <div style="flex:2">'
        f'    <b style="color:{TEXT};font-size:15px">{name}</b>'
        f'    <br><small style="color:{MUTED}">{sym}{(" · " + detail_l) if detail_l else ""}</small>'
        f'  </div>'
        f'  <div style="text-align:right">'
        f'    <b style="color:{TEXT};font-size:16px">₹{price:,.2f}</b>'
        f'    <br><span style="color:{col};font-weight:700;font-size:14px">{fmt_pct(chg_pct)}</span>'
        f'    {("<br><small style='color:{MUTED}'>" + detail_r + "</small>") if detail_r else ""}'
        f'  </div>'
        f'</div>',
        unsafe_allow_html=True,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Cached data
# ══════════════════════════════════════════════════════════════════════════════

@st.cache_data(ttl=3600)
def _movers() -> tuple[list, list]:
    return _fetch_movers(5) if MCP_OK else ([], [])

@st.cache_data(ttl=3600)
def _all_movers() -> tuple[list, list]:
    return _fetch_movers_all() if MCP_OK else ([], [])

@st.cache_data(ttl=3600)
def _sectors() -> list:
    return _fetch_sectors() if MCP_OK else []

@st.cache_data(ttl=300)
def _fii_dii() -> dict | None:
    return _fetch_fii_dii_live() if MCP_OK else None

@st.cache_data(ttl=3600)
def _fii_dii_stocks() -> dict | None:
    return _fetch_fii_dii_stocks_weekly() if MCP_OK else None

@st.cache_data(ttl=3600)
def _ipos() -> dict | None:
    return _fetch_ipo_calendar_live() if MCP_OK else None

@st.cache_data(ttl=3600)
def _mf() -> list:
    return _fetch_top_mf() if MCP_OK else []

@st.cache_data(ttl=120)
def _index(ticker: str) -> dict:
    try:
        h = yf.Ticker(ticker).history(period="2d")
        if h.empty or len(h) < 2:
            return {}
        last = float(h["Close"].iloc[-1])
        prev = float(h["Close"].iloc[-2])
        chg  = last - prev
        return {"v": last, "chg": chg, "pct": chg / prev * 100}
    except Exception:
        return {}

@st.cache_data(ttl=3600)
def _index_6m(ticker: str) -> dict:
    try:
        h = yf.Ticker(ticker).history(period="6mo")
        if h.empty or len(h) < 5:
            return {}
        closes = [round(float(c), 2) for c in h["Close"].tolist()]
        last  = closes[-1]
        prev1 = closes[-2]                         # yesterday
        idx7  = max(0, len(closes) - 6)            # ~5 trading days ≈ 7 calendar days
        prev7 = closes[idx7]
        chg1  = last - prev1
        return {
            "v":       last,
            "chg":     chg1,
            "pct":     chg1 / prev1 * 100,
            "pct_7d":  (last - prev7) / prev7 * 100,
            "closes":  closes,
        }
    except Exception:
        return {}

@st.cache_data(ttl=300)
def _fund(sym: str) -> dict:
    if not AGENT_OK:
        return {}
    try:
        return json.loads(analyze_fundamentals.invoke({"symbol": sym, "exchange": "NSE"}))
    except Exception:
        return {}

@st.cache_data(ttl=3600, show_spinner=False)
def _enrich(sym: str) -> str:
    if not (AGENT_OK and MCP_OK and enrich_symbol):
        return ""
    try:
        return enrich_symbol(sym)
    except Exception:
        return ""


_AI_TIMEOUT = 120  # seconds — hard deadline for answer_question calls

def _ask(question: str) -> str:
    """Run answer_question in a thread with a hard timeout; return error string on failure."""
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(answer_question, question)
        try:
            return fut.result(timeout=_AI_TIMEOUT)
        except concurrent.futures.TimeoutError:
            return (
                "⚠️ Analysis timed out (>2 min). "
                "Try a more focused question, e.g. 'Analyse RELIANCE fundamentals'."
            )
        except Exception as e:
            return f"⚠️ Error running analysis: {e}"


# ══════════════════════════════════════════════════════════════════════════════
# Page: Dashboard
# ══════════════════════════════════════════════════════════════════════════════

def page_dashboard() -> None:
    is_open  = _market_open() if MCP_OK else False
    ist_time = _ist_now() if MCP_OK else "—"
    s_cls    = "open" if is_open else "closed"
    s_text   = "NSE / BSE OPEN" if is_open else "NSE / BSE CLOSED"

    st.markdown(
        f'<div class="status-bar">'
        f'  {badge(s_text, s_cls)}'
        f'  <span>🕐 {ist_time}</span>'
        f'  {badge("7-Day Rolling", "accent")}'
        f'  <span style="margin-left:auto;font-size:12px">Yahoo Finance · up to 15-min delay</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    # ── Key indices — 6-month sparkline cards ────────────────────────────────
    sec("Key Indices — 6-Month Trend", "📊")
    index_tickers = {
        "Nifty 50":   "^NSEI",
        "Sensex":     "^BSESN",
        "Bank Nifty": "^NSEBANK",
        "Nifty IT":   "^CNXIT",
    }
    cols = st.columns(4)
    for col, (name, ticker) in zip(cols, index_tickers.items()):
        d = _index_6m(ticker)
        with col:
            if d and d.get("closes"):
                pct_7d      = d.get("pct_7d", 0)
                pct_1d      = d.get("pct", 0)
                trend_color = BULL if pct_7d >= 0 else BEAR
                fill_rgb    = "16,185,129" if pct_7d >= 0 else "239,68,68"
                fig = go.Figure()
                fig.add_trace(go.Scatter(
                    y=d["closes"],
                    mode="lines",
                    line=dict(color=trend_color, width=1.5),
                    fill="tozeroy",
                    fillcolor=f"rgba({fill_rgb},0.10)",
                    hoverinfo="skip",
                ))
                # Sparkline lives in bottom 40%; upper 60% is reserved for text annotations
                fig.update_layout(
                    height=190,
                    margin=dict(l=8, r=8, t=8, b=5),
                    plot_bgcolor=CARD,
                    paper_bgcolor=CARD,
                    showlegend=False,
                    xaxis=dict(visible=False, showgrid=False, zeroline=False),
                    yaxis=dict(visible=False, showgrid=False, zeroline=False,
                               domain=[0, 0.40]),
                    annotations=[
                        dict(x=0.04, y=0.98, xref="paper", yref="paper",
                             text=name, showarrow=False,
                             xanchor="left", yanchor="top",
                             font=dict(color=MUTED, size=12, family="Inter")),
                        dict(x=0.04, y=0.84, xref="paper", yref="paper",
                             text=f"{d['v']:,.2f}", showarrow=False,
                             xanchor="left", yanchor="top",
                             font=dict(color=TEXT, size=20, family="Inter")),
                        dict(x=0.04, y=0.64, xref="paper", yref="paper",
                             text=f"{fmt_pct(pct_7d)}  7d", showarrow=False,
                             xanchor="left", yanchor="top",
                             font=dict(color=trend_color, size=13, family="Inter")),
                        dict(x=0.97, y=0.98, xref="paper", yref="paper",
                             text=f"1d: {fmt_pct(pct_1d)}", showarrow=False,
                             xanchor="right", yanchor="top",
                             font=dict(color=MUTED, size=11, family="Inter")),
                    ],
                )
                col.plotly_chart(fig, use_container_width=True,
                                 config={"displayModeBar": False})
            else:
                col.metric(name, "—", "data unavailable")

    st.markdown("<br>", unsafe_allow_html=True)

    # Session state for sector filter
    if "sector_filter" not in st.session_state:
        st.session_state.sector_filter = None

    left, right = st.columns([3, 2], gap="large")

    # ── Sector performance — 7-day rolling (click a bar to filter movers) ────
    with left:
        active_filter = st.session_state.get("sector_filter")
        hint = (f" · <span style='color:{ACCENT};font-size:13px'>"
                f"Click a bar to filter movers</span>") if not active_filter else (
                f" · <span style='color:{AMBER};font-size:13px'>"
                f"Filtered: {active_filter}</span>")
        st.markdown(
            f'<div class="sec-head">🗂️ Sector Performance · 7-Day Net{hint}</div>',
            unsafe_allow_html=True,
        )
        sectors = _sectors()
        if sectors:
            # Dim non-selected bars when a filter is active
            def _bar_color(s: dict) -> str:
                base_pos = "16,185,129"
                base_neg = "239,68,68"
                rgb = base_pos if s["change_pct"] >= 0 else base_neg
                if active_filter and s["sector"] != active_filter:
                    return f"rgba({rgb},0.25)"
                return f"rgba({rgb},1)"

            fig = go.Figure()
            fig.add_trace(go.Bar(
                x=[s["change_pct"] for s in sectors],
                y=[s["sector"]     for s in sectors],
                orientation="h",
                marker_color=[_bar_color(s) for s in sectors],
                text=[f"{s['change_pct']:+.2f}%" for s in sectors],
                textposition="outside",
                hovertemplate="%{y}: %{x:+.2f}%<extra></extra>",
            ))
            fig.update_layout(
                height=310, plot_bgcolor=CARD, paper_bgcolor=CARD,
                font=dict(color=TEXT, size=12, family="Inter"),
                margin=dict(l=8, r=60, t=8, b=8),
                xaxis=dict(showgrid=False, zeroline=True, zerolinecolor=BORDER),
                yaxis=dict(showgrid=False),
                showlegend=False,
                clickmode="event",
            )
            event = st.plotly_chart(
                fig, on_select="rerun", key="sector_chart",
                use_container_width=True, config={"displayModeBar": False},
            )
            # Handle click — update sector filter
            if event and hasattr(event, "selection"):
                pts = event.selection.get("points", [])
                if pts:
                    clicked = pts[0].get("y") or pts[0].get("label", "")
                    if clicked:
                        st.session_state.sector_filter = (
                            None if st.session_state.sector_filter == clicked else clicked
                        )
                else:
                    st.session_state.sector_filter = None
            if active_filter:
                if st.button(f"✕ Clear filter: {active_filter}",
                             key="clear_sector_btn", type="secondary"):
                    st.session_state.sector_filter = None
                    st.rerun()
        else:
            st.info("Sector data unavailable.")

    # ── Top movers — 7-day rolling, all Nifty sector stocks ──────────────────
    with right:
        active_filter = st.session_state.get("sector_filter")

        if active_filter:
            # Filter from the FULL ranked list so we always get top-5 within sector
            all_g, all_l = _all_movers()
            valid_sectors = _SECTOR_FILTER_MAP.get(active_filter, {active_filter})
            show_gainers = [g for g in all_g if g["sector"] in valid_sectors][:5]
            show_losers  = [l for l in all_l if l["sector"] in valid_sectors][:5]
            label_sfx    = f" · {active_filter}"
        else:
            show_gainers, show_losers = _movers()  # pre-sliced top-5 globally
            label_sfx    = " · All Sectors"

        tab_g, tab_l = st.tabs(["▲ Gainers", "▼ Losers"])
        with tab_g:
            sec(f"Top Gainers · 7-Day{label_sfx}", "📈")
            if show_gainers:
                for g in show_gainers:
                    stock_row(g["symbol"], g["name"], g["price_inr"],
                              g["change_pct"], g["sector"],
                              f"Vol {g['volume']:,}")
            else:
                st.info("No gainers found for this sector.")
        with tab_l:
            sec(f"Top Losers · 7-Day{label_sfx}", "📉")
            if show_losers:
                for lo in show_losers:
                    stock_row(lo["symbol"], lo["name"], lo["price_inr"],
                              lo["change_pct"], lo["sector"],
                              f"Vol {lo['volume']:,}")
            else:
                st.info("No losers found for this sector.")

    # ── FII/DII aggregate snapshot ───────────────────────────────────────────
    fii_data = _fii_dii()
    if fii_data:
        sec("Institutional Activity Snapshot", "🏦")
        fii = fii_data.get("fii", {})
        dii = fii_data.get("dii", {})
        fc1, fc2, fc3 = st.columns(3)
        nf = fii.get("net_activity_cr", 0)
        nd = dii.get("net_activity_cr", 0)
        fc1.metric("FII Net", f"₹{nf:+,.2f} Cr", fii.get("direction", ""))
        fc2.metric("DII Net", f"₹{nd:+,.2f} Cr", dii.get("direction", ""))
        net_total = nf + nd
        fc3.metric("Combined", f"₹{net_total:+,.2f} Cr",
                   "Net Buying" if net_total >= 0 else "Net Selling")

    # ── FII/DII top individual stocks — 7-day bulk/block deals ───────────────
    st.markdown("<br>", unsafe_allow_html=True)
    sec("Top Individual Stocks — FII / DII Buys · 30-Day (Bulk & Block Deals)", "📋")
    inst_data = _fii_dii_stocks()
    if inst_data:
        fii_top = inst_data.get("fii_top_stocks", [])
        dii_top = inst_data.get("dii_top_stocks", [])
        as_of   = inst_data.get("as_of", "")
        if as_of:
            st.markdown(
                f'<div style="font-size:11px;color:{MUTED};margin-bottom:8px">As of {as_of}</div>',
                unsafe_allow_html=True,
            )
        ic1, ic2 = st.columns(2)

        def _inst_row(sym: str, name: str, value_cr: float) -> None:
            val_str = f"₹{value_cr:,.2f} Cr" if value_cr else "—"
            st.markdown(
                f'<div class="srow">'
                f'  <div style="flex:2">'
                f'    <b style="color:{TEXT};font-size:14px">{name}</b>'
                f'    <br><small style="color:{MUTED}">{sym}</small>'
                f'  </div>'
                f'  <div style="text-align:right">'
                f'    <b style="color:{ACCENT};font-size:14px">{val_str}</b>'
                f'    <br><small style="color:{MUTED}">Buy Value</small>'
                f'  </div>'
                f'</div>',
                unsafe_allow_html=True,
            )

        with ic1:
            st.markdown(
                f'<div style="font-size:13px;font-weight:700;color:{ACCENT};'
                f'margin-bottom:8px;padding:4px 0;border-bottom:1px solid {BORDER}">FII Top Buys</div>',
                unsafe_allow_html=True,
            )
            if fii_top:
                for s in fii_top:
                    _inst_row(s["symbol"], s["name"] or s["symbol"], s.get("value_cr", 0))
            else:
                st.markdown(
                    f'<div style="color:{MUTED};padding:10px 0;font-size:13px">'
                    f'No FII bulk/block deal data for this period.</div>',
                    unsafe_allow_html=True,
                )

        with ic2:
            st.markdown(
                f'<div style="font-size:13px;font-weight:700;color:{AMBER};'
                f'margin-bottom:8px;padding:4px 0;border-bottom:1px solid {BORDER}">DII Top Buys</div>',
                unsafe_allow_html=True,
            )
            if dii_top:
                for s in dii_top:
                    _inst_row(s["symbol"], s["name"] or s["symbol"], s.get("value_cr", 0))
            else:
                st.markdown(
                    f'<div style="color:{MUTED};padding:10px 0;font-size:13px">'
                    f'No DII bulk/block deal data for this period.</div>',
                    unsafe_allow_html=True,
                )
    else:
        st.markdown(
            f'<div style="color:{MUTED};padding:14px 18px;background:{CARD};'
            f'border-radius:10px;border:1px solid {BORDER};font-size:13px">'
            f'Individual FII/DII stock data (bulk & block deals) is currently unavailable. '
            f'This requires live NSE API access.</div>',
            unsafe_allow_html=True,
        )


# ══════════════════════════════════════════════════════════════════════════════
# Page: Top Movers
# ══════════════════════════════════════════════════════════════════════════════

def page_movers() -> None:
    sec("7-Day Top Movers — Nifty 500 (Mkt Cap > ₹5,000 Cr)", "📈")
    gainers, losers = _movers()

    # Pre-load fundamentals + news notes for every stock so expanders are instant
    all_stocks = gainers + losers
    prefund:  dict[str, dict] = {}
    prenotes: dict[str, str]  = {}
    if all_stocks and AGENT_OK:
        prog = st.progress(0, text="Loading market intelligence…")
        total = len(all_stocks)
        for i, s in enumerate(all_stocks):
            sym = s["symbol"]
            prog.progress(i / total, text=f"Loading {sym} ({i + 1}/{total})…")
            prefund[sym]  = _fund(sym)
            prenotes[sym] = _enrich(sym)
        prog.progress(1.0, text="Ready!")
        prog.empty()

    tab_g, tab_l = st.tabs(["📈 Top Gainers", "📉 Top Losers"])

    def _render(stocks: list, is_gain: bool) -> None:
        arrow = "▲" if is_gain else "▼"
        for s in stocks:
            sym = s["symbol"]
            pct = s["change_pct"]

            with st.expander(
                f"#{s['rank']}  {s['name']}  ·  ₹{s['price_inr']:,.2f}  "
                f"{arrow} {abs(pct):.2f}%  ·  {s['sector']}",
                expanded=False,
            ):
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Price",      f"₹{s['price_inr']:,.2f}", fmt_pct(pct))
                c2.metric("Change",     f"₹{s['change_inr']:+,.2f}")
                delv = s.get("delivery_pct", 0)
                c3.metric("Delivery %", f"{delv:.1f}%" if delv else "—")
                c4.metric("Sector",     s["sector"])

                fund      = prefund.get(sym, {})
                notes_txt = prenotes.get(sym, "")

                if fund and "hype_assessment" in fund:
                    hype  = fund["hype_assessment"]
                    mkt   = fund.get("market_data", {})
                    val   = fund.get("valuation", {})
                    fin   = fund.get("financial_health", {})
                    grow  = fund.get("growth", {})
                    risk  = hype.get("hype_risk", "Unknown")
                    r_cls = "bear" if risk == "High" else "neutral" if risk == "Medium" else "bull"

                    st.markdown("<br>", unsafe_allow_html=True)
                    st.markdown(
                        f'{badge(f"Hype Risk: {risk}", r_cls)}&nbsp;'
                        f'{badge(hype.get("verdict", ""), r_cls)}',
                        unsafe_allow_html=True,
                    )
                    st.markdown("<br>", unsafe_allow_html=True)

                    f1, f2, f3, f4, f5, f6 = st.columns(6)
                    f1.metric("Mkt Cap",    fmt_cr(mkt.get("market_cap_cr")))
                    f2.metric("P/E (TTM)",  f'{val.get("pe_trailing") or "—"}')
                    f3.metric("P/B (TTM)",  f'{val.get("pb_ratio") or "—"}')
                    f4.metric("D/E",        f'{fin.get("debt_to_equity") or "—"}')
                    f5.metric("Rev Growth", f'{grow.get("revenue_growth_yoy_pct") or "—"}%')
                    f6.metric("EPS (TTM)",  f'₹{grow.get("eps_ttm") or "—"}')

                    # ── Momentum sustainability verdict ───────────────────
                    ms = fund.get("momentum_sustainability", {})
                    if ms:
                        verdict = ms.get("sustainability_verdict", "")
                        rsi_v   = ms.get("rsi_14")
                        wk_ret  = ms.get("weekly_return_pct")
                        mo_ret  = ms.get("monthly_return_pct")
                        wvr     = ms.get("weekly_vol_ratio_vs_3mo")
                        v_low   = verdict.startswith("LOW")
                        v_mod   = verdict.startswith("MODERATE")
                        v_cls   = "bear" if v_low else "neutral" if v_mod else "bull"
                        v_icon  = "🔴" if v_low else "🟡" if v_mod else "🟢"
                        st.markdown("<br>", unsafe_allow_html=True)
                        st.markdown(
                            f'<div class="card card-{v_cls}" style="padding:12px 16px">'
                            f'<b style="font-size:13px">⚡ Momentum Sustainability</b><br>'
                            f'<span style="font-size:13px">{v_icon} {verdict}</span>'
                            f'</div>',
                            unsafe_allow_html=True,
                        )
                        ms_c1, ms_c2, ms_c3, ms_c4 = st.columns(4)
                        ms_c1.metric("RSI (14)",     f"{rsi_v:.1f}" if rsi_v is not None else "—")
                        ms_c2.metric("5-Day Return", f"{wk_ret:+.1f}%" if wk_ret is not None else "—")
                        ms_c3.metric("20-Day Return", f"{mo_ret:+.1f}%" if mo_ret is not None else "—")
                        ms_c4.metric("Vol Ratio (1W/3M)", f"{wvr:.1f}×" if wvr is not None else "—")

                    # Notes — signal bullets (single "Notes:" heading)
                    all_sigs = (
                        hype.get("hype_signals", []) + hype.get("genuine_value_signals", [])
                    )
                    st.markdown("<br>", unsafe_allow_html=True)
                    st.markdown("**Notes:**")
                    if all_sigs:
                        for sig in all_sigs:
                            bad = any(w in sig.lower()
                                      for w in ["hype", "spike", "negative", "high p/e",
                                                "overbought", "reversal", "flip", "pump"])
                            st.markdown(f'{"🔴" if bad else "🟢"} {sig}')
                    else:
                        st.markdown("ℹ️ No hype signals detected.")

                    # News analysis — extract from enrich string (signals already shown above)
                    if notes_txt:
                        news_body = ""
                        for marker in ["News & World Analysis:", "Recent Headlines:"]:
                            idx = notes_txt.find(marker)
                            if idx != -1:
                                news_body = notes_txt[idx:].strip()
                                break
                        if news_body:
                            st.markdown(f"**{news_body.split(chr(10))[0]}**")
                            remainder = news_body[news_body.find("\n"):].strip()
                            if remainder:
                                st.markdown(remainder)

                elif not AGENT_OK:
                    st.markdown("<br>", unsafe_allow_html=True)
                    st.info("Add `GROQ_API_KEY` (or `OPENAI_API_KEY`) to `.env` to enable fundamentals.")

                # View Chart button — navigates to Chart Analysis tab with symbol pre-filled
                st.markdown("<br>", unsafe_allow_html=True)
                if st.button(f"📊 View Chart for {sym}", key=f"chart_btn_{sym}_{is_gain}"):
                    st.session_state["_chart_sym"] = sym
                    st.session_state["nav_radio"] = "🕯️  Chart Analysis"
                    st.rerun()

    with tab_g:
        if gainers:
            _render(gainers, True)
        else:
            st.info("Gainers data unavailable.")

    with tab_l:
        if losers:
            _render(losers, False)
        else:
            st.info("Losers data unavailable.")

    # ── AI Assistant chatbox ──────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown(f'<hr style="border-color:{BORDER};margin:8px 0 20px">', unsafe_allow_html=True)
    sec("Ask the AI Assistant", "🤖")
    st.markdown(
        f'<p style="color:{MUTED};font-size:13px;margin:-8px 0 12px">Ask questions about these '
        f'movers, compare with other stocks, or request deeper analysis.</p>',
        unsafe_allow_html=True,
    )

    if not AGENT_OK:
        st.info("Add `GROQ_API_KEY` (or `OPENAI_API_KEY`) to `.env` to enable the AI assistant.")
    else:
        if "movers_chat" not in st.session_state:
            st.session_state.movers_chat = []

        # Suggested questions (shown only when chat is empty)
        if not st.session_state.movers_chat:
            _movers_suggestions = [
                "How do these top movers compare to Deep Industries?",
                "Are any of these showing hype signals worth watching?",
                "What sectors are driving today's gains?",
                "Give me a fundamental analysis of the top gainer",
            ]
            sq_cols = st.columns(2)
            for i, q in enumerate(_movers_suggestions):
                if sq_cols[i % 2].button(q, key=f"msq_{i}", use_container_width=True):
                    st.session_state._movers_q_pending = q

        # Chat history
        for msg in st.session_state.movers_chat:
            with st.chat_message(msg["role"], avatar="👤" if msg["role"] == "user" else "📊"):
                st.markdown(msg["content"])

        # Input
        _mpending = st.session_state.pop("_movers_q_pending", None)
        mquery = st.chat_input("Ask about these stocks…", key="movers_chat_input") or _mpending

        if mquery:
            st.session_state.movers_chat.append({"role": "user", "content": mquery})
            with st.chat_message("user", avatar="👤"):
                st.markdown(mquery)
            with st.chat_message("assistant", avatar="📊"):
                with st.spinner("Analysing… (may take up to 2 min on first run)"):
                    mresponse = _ask(mquery)
                st.markdown(mresponse)
            st.session_state.movers_chat.append({"role": "assistant", "content": mresponse})

        if st.session_state.movers_chat:
            st.markdown("<br>", unsafe_allow_html=True)
            if st.button("🗑️ Clear conversation", key="movers_clr"):
                st.session_state.movers_chat = []
                st.rerun()


# ══════════════════════════════════════════════════════════════════════════════
# Page: Chart Analysis
# ══════════════════════════════════════════════════════════════════════════════

def page_charts() -> None:
    sec("Candlestick Analysis", "🕯️")

    # Pre-fill symbol if navigated from Movers page via "View Chart" button
    _pre = st.session_state.pop("_chart_sym", None)
    if _pre:
        st.session_state["chart_custom"] = _pre

    st.markdown(
        f'<p style="color:{MUTED};font-size:13px;margin:-6px 0 10px">'
        f'Works for <b>any NSE/BSE stock</b> — Nifty 50, mid-caps, small-caps, sector stocks. '
        f'Pick from the dropdown or type any symbol directly.</p>',
        unsafe_allow_html=True,
    )

    c1, c2, c3 = st.columns([3, 2, 1])
    with c1:
        sym_sel  = st.selectbox("Nifty 50 Quick Pick", NIFTY50_SYMBOLS, key="chart_sym")
    with c2:
        custom   = st.text_input(
            "Any NSE/BSE symbol (overrides dropdown)",
            placeholder="e.g. KPITTECH, CDSL, JAINPLAS",
            key="chart_custom",
        )
    with c3:
        exchange = st.selectbox("Exchange", ["NSE", "BSE"], key="chart_exch")

    symbol = custom.strip().upper() if custom.strip() else sym_sel

    with st.spinner(f"Loading {symbol}…"):
        df_full = fetch_data(symbol, exchange)

    if df_full.empty or len(df_full) < 5:
        card(
            f'<h4 style="color:{BEAR};margin:0">No data for {symbol}</h4>'
            f'<p style="color:{MUTED};margin:6px 0 0">Check the symbol and try again.</p>',
            "bear",
        )
        return

    display  = df_full.tail(20)
    patterns = detect_patterns(display)
    sup, res = compute_support_resistance(df_full)
    trend    = detect_trend(display)
    summary  = build_summary(df_full, trend, patterns, symbol)
    outlook  = build_outlook(display, sup, res)
    fig      = plot_chart(df_full, patterns, sup, res, symbol)

    last  = float(display["Close"].iloc[-1])
    prev  = float(display["Close"].iloc[-2])
    chg   = last - prev
    chg_p = chg / prev * 100
    sma_v = display["SMA20"].iloc[-1]

    # ── Metrics ──────────────────────────────────────────────────────────────
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Price",        f"₹{last:,.2f}",                  fmt_pct(chg_p))
    m2.metric("Day Change",   f"₹{chg:+,.2f}")
    m3.metric("20-Sess High", f"₹{float(display['High'].max()):,.2f}")
    m4.metric("20-Sess Low",  f"₹{float(display['Low'].min()):,.2f}")
    m5.metric("Volume",       f"{int(display['Volume'].iloc[-1]):,}")

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Trend + SMA badge ────────────────────────────────────────────────────
    t_cls = "bull" if trend == "Bullish" else "bear" if trend == "Bearish" else "neutral"
    sma_txt = ""
    if not pd.isna(sma_v):
        sma_col = BULL if last > sma_v else BEAR
        sma_pos = "above" if last > sma_v else "below"
        sma_txt = (f'&nbsp;&nbsp;<span style="color:{sma_col};font-size:13px">'
                   f'Price {sma_pos} 20 SMA (₹{sma_v:,.2f})</span>')
    st.markdown(
        f'{badge(f"Trend: {trend}", t_cls)}{sma_txt}',
        unsafe_allow_html=True,
    )
    st.markdown("<br>", unsafe_allow_html=True)

    # ── Summary ───────────────────────────────────────────────────────────────
    sec("Market Summary", "📝")
    t_col = BULL if trend == "Bullish" else BEAR if trend == "Bearish" else AMBER
    # Markdown isn't parsed inside an HTML block, so turn **bold** into <b> here.
    summary_html = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", summary)
    st.markdown(
        f'<div class="card card-{t_cls}" style="line-height:1.75;font-size:15px">{summary_html}</div>',
        unsafe_allow_html=True,
    )

    # ── Chart ────────────────────────────────────────────────────────────────
    sec("Candlestick Chart", "📈")
    st.plotly_chart(fig, use_container_width=True)

    # ── Patterns + Levels + Outlook ──────────────────────────────────────────
    p_col, lv_col = st.columns([3, 2], gap="large")

    with p_col:
        sec("Detected Patterns", "🔍")
        type_color = {"bullish": BULL, "bearish": BEAR, "indecision": AMBER}
        if patterns:
            rows = [patterns[i:i+3] for i in range(0, len(patterns), 3)]
            for row in rows:
                rcols = st.columns(3)
                for rc, p in zip(rcols, row):
                    pc   = type_color[p["type"]]
                    plbl = p["type"].capitalize()
                    pdt  = display.index[p["idx"]].strftime("%d %b")
                    rc.markdown(
                        f'<div class="card" style="border-left:3px solid {pc};padding:10px 14px">'
                        f'<b style="color:{pc}">{p["name"]}</b><br>'
                        f'<small style="color:{MUTED}">{plbl} · {pdt}</small></div>',
                        unsafe_allow_html=True,
                    )
        else:
            st.markdown(
                f'<p style="color:{MUTED}">No classical patterns in the last 20 sessions.</p>',
                unsafe_allow_html=True,
            )

    with lv_col:
        sec("Key Levels", "📐")
        sc, rc = st.columns(2)
        with sc:
            st.markdown(f'<b style="color:{BULL}">Support</b>', unsafe_allow_html=True)
            for s in sorted(sup, reverse=True)[:4]:
                d = (last - s) / last * 100
                st.markdown(
                    f'<span style="color:{BULL}">▶ ₹{s:,.2f}</span>'
                    f'<small style="color:{MUTED}"> −{d:.1f}%</small>',
                    unsafe_allow_html=True,
                )
            if not sup:
                st.markdown(f'<span style="color:{MUTED}">None identified</span>', unsafe_allow_html=True)
        with rc:
            st.markdown(f'<b style="color:{BEAR}">Resistance</b>', unsafe_allow_html=True)
            for r in sorted(res)[:4]:
                d = (r - last) / last * 100
                st.markdown(
                    f'<span style="color:{BEAR}">▶ ₹{r:,.2f}</span>'
                    f'<small style="color:{MUTED}"> +{d:.1f}%</small>',
                    unsafe_allow_html=True,
                )
            if not res:
                st.markdown(f'<span style="color:{MUTED}">None identified</span>', unsafe_allow_html=True)

    sec("Trade Outlook", "🎯")
    oc1, oc2 = st.columns(2)
    with oc1:
        st.markdown(
            f'<div style="background:#071a10;padding:18px;border-radius:10px;border:1px solid {BULL}">'
            f'<h4 style="color:{BULL};margin:0 0 10px">🟢 Bullish Scenario</h4>'
            f'<table style="width:100%;color:{TEXT};font-size:14px;border-collapse:collapse">'
            f'<tr><td style="color:{MUTED};width:110px">Breakout</td>'
            f'<td><b>{outlook["bullish"]["condition"]}</b></td></tr>'
            f'<tr><td style="color:{MUTED}">Target</td>'
            f'<td><b style="color:{BULL}">{outlook["bullish"]["target"]}</b></td></tr>'
            f'<tr><td style="color:{MUTED}">Stop-loss</td>'
            f'<td><b>{outlook["bullish"]["stop"]}</b></td></tr>'
            f'</table></div>',
            unsafe_allow_html=True,
        )
    with oc2:
        st.markdown(
            f'<div style="background:#1a0707;padding:18px;border-radius:10px;border:1px solid {BEAR}">'
            f'<h4 style="color:{BEAR};margin:0 0 10px">🔴 Bearish Scenario</h4>'
            f'<table style="width:100%;color:{TEXT};font-size:14px;border-collapse:collapse">'
            f'<tr><td style="color:{MUTED};width:110px">Breakdown</td>'
            f'<td><b>{outlook["bearish"]["condition"]}</b></td></tr>'
            f'<tr><td style="color:{MUTED}">Target</td>'
            f'<td><b style="color:{BEAR}">{outlook["bearish"]["target"]}</b></td></tr>'
            f'<tr><td style="color:{MUTED}">Stop-loss</td>'
            f'<td><b>{outlook["bearish"]["stop"]}</b></td></tr>'
            f'</table></div>',
            unsafe_allow_html=True,
        )


# ══════════════════════════════════════════════════════════════════════════════
# Page: AI Assistant
# ══════════════════════════════════════════════════════════════════════════════

EXAMPLE_QUERIES = [
    "What are the top Nifty 50 gainers today?",
    "Analyse RELIANCE fundamentals",
    "Sector performance & FII/DII activity",
    "Candlestick patterns for HDFCBANK",
    "Top losers with hype risk assessment",
    "Give me an outlook for TCS stock",
]


def page_ai_chat() -> None:
    sec("AI Market Assistant", "🤖")

    if not AGENT_OK:
        st.markdown(
            f'<div class="card card-bear">'
            f'<b style="color:{BEAR}">⚠️ LLM API key not configured</b><br>'
            f'<span style="color:{MUTED}">Add <code>GROQ_API_KEY=gsk_…</code> (or <code>OPENAI_API_KEY</code>) to your '
            f'<code>.env</code> file and restart the app.</span>'
            f'</div>',
            unsafe_allow_html=True,
        )
        return

    if "chat" not in st.session_state:
        st.session_state.chat = []

    # Example queries (only when chat is empty)
    if not st.session_state.chat:
        st.markdown(
            f'<p style="color:{MUTED};font-size:14px;margin-bottom:10px">'
            f'Ask about markets, stocks, patterns, or sectors. Try:</p>',
            unsafe_allow_html=True,
        )
        eg_cols = st.columns(3)
        for i, ex in enumerate(EXAMPLE_QUERIES):
            if eg_cols[i % 3].button(ex, key=f"eg_{i}", use_container_width=True):
                st.session_state._pending = ex

    # Render history
    for msg in st.session_state.chat:
        avatar = "👤" if msg["role"] == "user" else "📊"
        with st.chat_message(msg["role"], avatar=avatar):
            st.markdown(msg["content"])

    # Handle pending example query
    pending = st.session_state.pop("_pending", None)

    query = st.chat_input("Ask about Nifty, stocks, sectors, patterns…") or pending

    if query:
        st.session_state.chat.append({"role": "user", "content": query})
        with st.chat_message("user", avatar="👤"):
            st.markdown(query)

        with st.chat_message("assistant", avatar="📊"):
            with st.spinner("Analysing markets… (may take up to 2 min on first run)"):
                response = _ask(query)
            st.markdown(response)

        st.session_state.chat.append({"role": "assistant", "content": response})

    if st.session_state.chat:
        st.markdown("<br>", unsafe_allow_html=True)
        if st.button("🗑️ Clear conversation", key="clr"):
            st.session_state.chat = []
            st.rerun()


# ══════════════════════════════════════════════════════════════════════════════
# Page: FII / DII
# ══════════════════════════════════════════════════════════════════════════════

def page_fii_dii() -> None:
    sec("FII / DII Institutional Activity", "🏦")

    data = _fii_dii()
    if not data:
        st.info("FII/DII data unavailable. The NSE session may need refresh.")
        return

    fii = data.get("fii", {})
    dii = data.get("dii", {})

    def _inst_card(d: dict, label: str) -> None:
        net = d.get("net_activity_cr", 0)
        col = BULL if net >= 0 else BEAR
        cls = "bull" if net >= 0 else "bear"
        st.markdown(
            f'<div class="card card-{cls}">'
            f'  <p style="color:{MUTED};font-size:12px;font-weight:700;letter-spacing:1px;margin:0 0 10px">'
            f'     {label.upper()}</p>'
            f'  <div style="font-size:34px;font-weight:800;color:{col}">₹{net:+,.2f} Cr</div>'
            f'  <div style="color:{MUTED};margin:4px 0 12px">{d.get("direction","—")}</div>'
            f'  <hr style="border-color:{BORDER};margin:10px 0">'
            f'  <div style="display:flex;justify-content:space-between;font-size:14px">'
            f'    <div><div style="color:{MUTED};font-size:11px">Gross Buy</div>'
            f'         <b>₹{d.get("gross_buy_cr",0):,.2f} Cr</b></div>'
            f'    <div><div style="color:{MUTED};font-size:11px">Gross Sell</div>'
            f'         <b>₹{d.get("gross_sell_cr",0):,.2f} Cr</b></div>'
            f'    <div><div style="color:{MUTED};font-size:11px">Date</div>'
            f'         <b>{d.get("date","—")}</b></div>'
            f'  </div>'
            f'</div>',
            unsafe_allow_html=True,
        )

    c1, c2 = st.columns(2)
    with c1:
        _inst_card(fii, "Foreign Institutional Investors (FII / FPI)")
    with c2:
        _inst_card(dii, "Domestic Institutional Investors (DII)")

    nf, nd = fii.get("net_activity_cr", 0), dii.get("net_activity_cr", 0)
    context = (
        "FII and DII are both buying — strong institutional support." if nf > 0 and nd > 0
        else "FII selling absorbed by DII — domestic institutions providing market support." if nf < 0 and nd > 0
        else "FII buying offset by DII selling — foreign inflows meeting domestic profit-booking." if nf > 0 and nd < 0
        else "Both FII and DII are selling — broad institutional caution today."
    )
    combined = nf + nd
    cls = "bull" if combined >= 0 else "bear"
    card(
        f'<b>Combined Net:</b> <span style="color:{pct_color(combined)};font-size:18px;font-weight:800">'
        f'₹{combined:+,.2f} Cr</span><br>'
        f'<span style="color:{MUTED}">{context}</span>',
        cls,
    )


# ══════════════════════════════════════════════════════════════════════════════
# Page: IPO Calendar
# ══════════════════════════════════════════════════════════════════════════════

def page_ipos() -> None:
    sec("IPO Calendar — Upcoming Issues", "📅")

    data = _ipos()
    ipos = (data or {}).get("upcoming_ipos", [])

    if not ipos:
        st.info("No upcoming IPOs found or data unavailable.")
        return

    # Header row
    st.markdown(
        f'<div style="display:flex;padding:8px 18px;color:{MUTED};font-size:12px;'
        f'font-weight:700;letter-spacing:.6px;text-transform:uppercase;gap:8px">'
        f'<span style="flex:3">Company</span>'
        f'<span style="flex:2;text-align:center">Open / Close</span>'
        f'<span style="flex:1;text-align:center">Price Band</span>'
        f'<span style="flex:1;text-align:center">Issue Size</span>'
        f'<span style="flex:1;text-align:center">Lot</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    for ipo in ipos:
        st.markdown(
            f'<div class="srow" style="gap:8px">'
            f'  <div style="flex:3">'
            f'    <b style="color:{TEXT}">{ipo["company"]}</b>'
            f'    <br><small style="color:{MUTED}">{ipo.get("exchange","NSE/BSE")}</small>'
            f'  </div>'
            f'  <div style="flex:2;text-align:center">'
            f'    <b>{ipo.get("open_date","—")}</b>'
            f'    <span style="color:{MUTED}"> → </span>'
            f'    <b>{ipo.get("close_date","—")}</b>'
            f'  </div>'
            f'  <div style="flex:1;text-align:center;color:{ACCENT};font-weight:700">'
            f'    {ipo.get("price_band_inr","—")}'
            f'  </div>'
            f'  <div style="flex:1;text-align:center">{ipo.get("issue_size_cr","—")}</div>'
            f'  <div style="flex:1;text-align:center">{ipo.get("lot_size","—")}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )

    card(
        f'<small style="color:{MUTED}">Apply via UPI/ASBA through your bank or broker. '
        f'Allotment T+6 after close. Listing T+7. Past IPO returns do not predict future outcomes.</small>',
        "neutral",
    )


# ══════════════════════════════════════════════════════════════════════════════
# Page: Mutual Funds
# ══════════════════════════════════════════════════════════════════════════════

def page_mf() -> None:
    sec("Top Large-Cap Equity Funds — Ranked by 1Y Return", "💼")

    funds = _mf()
    if not funds:
        st.info("Mutual fund data unavailable.")
        return

    # Header
    st.markdown(
        f'<div style="display:flex;padding:8px 18px;color:{MUTED};font-size:12px;'
        f'font-weight:700;letter-spacing:.6px;text-transform:uppercase">'
        f'<span style="flex:4">Fund</span>'
        f'<span style="flex:1;text-align:center">NAV</span>'
        f'<span style="flex:1;text-align:center">1Y</span>'
        f'<span style="flex:1;text-align:center">3Y</span>'
        f'<span style="flex:1;text-align:center">5Y</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    for f in funds:
        r1 = f.get("return_1y_pct")
        r3 = f.get("return_3y_pct")
        r5 = f.get("return_5y_pct")
        rc = pct_color(r1 or 0)

        def _ret(v: float | None) -> str:
            return f'<b style="color:{pct_color(v or 0)}">{v:+.1f}%</b>' if v else "—"

        st.markdown(
            f'<div class="srow">'
            f'  <div style="flex:4">'
            f'    <b style="color:{TEXT}">#{f["rank"]} {f["name"]}</b>'
            f'    <br><small style="color:{MUTED}">{f["amc"]}</small>'
            f'  </div>'
            f'  <div style="flex:1;text-align:center">₹{f.get("nav_inr","—")}</div>'
            f'  <div style="flex:1;text-align:center">{_ret(r1)}</div>'
            f'  <div style="flex:1;text-align:center">{_ret(r3)}</div>'
            f'  <div style="flex:1;text-align:center">{_ret(r5)}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )

    card(
        f'<small style="color:{MUTED}">NAV data via AMFI (mfapi.in) · Direct Growth plans · '
        f'Returns calculated from NAV history · Past returns ≠ future performance · '
        f'Ranked by 1-year return</small>',
        "neutral",
    )


# ══════════════════════════════════════════════════════════════════════════════
# Sidebar
# ══════════════════════════════════════════════════════════════════════════════

NAV = {
    "🏠  Overview":        "dashboard",
    "📈  Top Movers":      "movers",
    "🕯️  Chart Analysis": "charts",
    "🤖  AI Assistant":    "ai_chat",
    "🏦  FII / DII":       "fii_dii",
    "📅  IPO Calendar":    "ipos",
    "💼  Mutual Funds":    "mf",
}


def _sidebar() -> str:
    with st.sidebar:
        # Brand
        st.markdown(
            f'<div style="padding:20px 4px 18px">'
            f'  <div style="font-size:22px;font-weight:800;color:{ACCENT};letter-spacing:-.5px">📊 Weekly MarketLens</div>'
            f'  <div style="font-size:12px;color:{MUTED};margin-top:2px">7-Day Rolling Market Intelligence</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        st.markdown(f'<hr style="border-color:{BORDER};margin:0 0 10px">', unsafe_allow_html=True)

        # Nav — key="nav_radio" lets us navigate programmatically via session_state
        selected = st.radio("nav", list(NAV.keys()), label_visibility="collapsed", key="nav_radio")

        st.markdown(f'<hr style="border-color:{BORDER};margin:10px 0">', unsafe_allow_html=True)

        # Live Nifty ticker
        n = _index("^NSEI")
        if n:
            nc = pct_color(n["pct"])
            st.markdown(
                f'<div style="background:{CARD};padding:12px 16px;border-radius:10px;border:1px solid {BORDER}">'
                f'  <div style="font-size:11px;color:{MUTED};font-weight:700;letter-spacing:.8px">NIFTY 50</div>'
                f'  <div style="font-size:22px;font-weight:800;color:{TEXT};margin:4px 0">{n["v"]:,.2f}</div>'
                f'  <span style="color:{nc};font-weight:700">{fmt_pct(n["pct"])}</span>'
                f'  <span style="color:{MUTED};font-size:12px"> ({n["chg"]:+,.1f})</span>'
                f'</div>',
                unsafe_allow_html=True,
            )

        st.markdown("<br>", unsafe_allow_html=True)

        # Status pills
        ai_ok  = AGENT_OK
        ai_col = BULL if ai_ok else BEAR
        dt_col = BULL if MCP_OK else AMBER
        st.markdown(
            f'<div style="font-size:12px;color:{MUTED};margin-bottom:6px">System Status</div>'
            f'<span style="color:{ai_col}">● AI {"Ready" if ai_ok else "No Key"}</span>&nbsp;&nbsp;'
            f'<span style="color:{dt_col}">● Data {"Live" if MCP_OK else "Limited"}</span>',
            unsafe_allow_html=True,
        )

        st.markdown("<br>", unsafe_allow_html=True)

        if st.button("🔄 Refresh All", use_container_width=True):
            st.cache_data.clear()
            st.rerun()

        st.markdown(
            f'<br><div style="font-size:11px;color:{MUTED};line-height:1.6">'
            f'Data: Yahoo Finance · NSE India · mfapi.in<br>'
            f'⚠️ For informational purposes only.<br>'
            f'Not financial advice. SEBI disclaimer applies.</div>',
            unsafe_allow_html=True,
        )

    return NAV[selected]


# ══════════════════════════════════════════════════════════════════════════════
# Main
# ══════════════════════════════════════════════════════════════════════════════

def main() -> None:
    _inject_css()
    page = _sidebar()

    dispatch = {
        "dashboard": page_dashboard,
        "movers":    page_movers,
        "charts":    page_charts,
        "ai_chat":   page_ai_chat,
        "fii_dii":   page_fii_dii,
        "ipos":      page_ipos,
        "mf":        page_mf,
    }
    dispatch[page]()

    # Footer
    st.markdown(
        f'<hr style="border-color:{BORDER};margin-top:40px">'
        f'<div style="text-align:center;color:{MUTED};font-size:12px;padding-bottom:20px">'
        f'MarketLens · India Market Intelligence · '
        f'Data sourced from Yahoo Finance, NSE India, AMFI · '
        f'⚠️ Not financial advice</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
