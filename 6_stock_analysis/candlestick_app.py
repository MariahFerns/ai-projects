import streamlit as st
import yfinance as yf
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

NIFTY50_SYMBOLS = [
    "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
    "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
    "BPCL", "BRITANNIA", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT",
    "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO",
    "HINDALCO", "HINDUNILVR", "ICICIBANK", "INFY", "ITC", "JIOFIN",
    "JSWSTEEL", "KOTAKBANK", "LT", "LTIM", "MARUTI", "NESTLEIND", "NTPC",
    "ONGC", "POWERGRID", "RELIANCE", "SBILIFE", "SBIN", "SHRIRAMFIN",
    "SUNPHARMA", "TATAMOTORS", "TATACONSUM", "TATASTEEL", "TCS", "TECHM",
    "TITAN", "TRENT", "WIPRO",
]

BULL_COLOR = "#26a69a"
BEAR_COLOR = "#ef5350"
NEUT_COLOR = "#f9a825"
BG_COLOR   = "#0e1117"
CARD_BG    = "#1e1e2e"


# ── Data ──────────────────────────────────────────────────────────────────────

@st.cache_data(ttl=300)
def fetch_data(symbol: str, exchange: str = "NSE") -> pd.DataFrame:
    suffix = ".NS" if exchange.upper() == "NSE" else ".BO"
    df = yf.Ticker(f"{symbol.upper()}{suffix}").history(period="3mo")
    if df.empty:
        return df
    df = df[["Open", "High", "Low", "Close", "Volume"]].copy()
    df.index = pd.to_datetime(df.index).tz_localize(None)
    df["SMA20"] = df["Close"].rolling(20).mean()
    return df


# ── Pattern Detection ─────────────────────────────────────────────────────────

def detect_patterns(df: pd.DataFrame) -> list[dict]:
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

    slope   = (c[-1] - c[0]) / c[0] * 100
    uptrend = slope > 2

    patterns = []

    for i in range(2, n):
        a, b_, d = i - 2, i - 1, i

        # Three Inside Up (3-candle bullish confirmation)
        if (red(a) and green(b_) and green(d)
                and o[b_] > c[a] and c[b_] < o[a]
                and body(b_) < 0.5 * body(a)
                and c[d] > o[a]):
            patterns.append({"idx": i, "name": "Three Inside Up",
                              "type": "bullish", "pos": "below"})
            continue

        # Bearish Engulfing
        if green(b_) and red(d) and o[d] >= c[b_] and c[d] <= o[b_]:
            patterns.append({"idx": i, "name": "Bearish Engulfing",
                              "type": "bearish", "pos": "above"})
            continue

        # Dark Cloud Cover
        if (green(b_) and red(d) and o[d] > h[b_]
                and c[d] < (o[b_] + c[b_]) / 2 and c[d] > o[b_]):
            patterns.append({"idx": i, "name": "Dark Cloud Cover",
                              "type": "bearish", "pos": "above"})
            continue

        # Bullish Harami
        if (red(b_) and green(d)
                and o[d] > c[b_] and c[d] < o[b_]
                and body(d) < 0.5 * body(b_)):
            patterns.append({"idx": i, "name": "Bullish Harami",
                              "type": "bullish", "pos": "below"})
            continue

        # Doji
        if rng(d) > 0 and body(d) / rng(d) < 0.1:
            patterns.append({"idx": i, "name": "Doji",
                              "type": "indecision", "pos": "above"})
            continue

        # Hanging Man (small body at top, long lower wick, in uptrend)
        if (rng(d) > 0 and lower_wick(d) > 2 * body(d)
                and upper_wick(d) < 0.3 * rng(d) and uptrend):
            patterns.append({"idx": i, "name": "Hanging Man",
                              "type": "indecision", "pos": "above"})

    return patterns


# ── Support & Resistance ──────────────────────────────────────────────────────

def compute_support_resistance(df: pd.DataFrame, window: int = 4) -> tuple[list, list]:
    h  = df["High"].values
    lv = df["Low"].values
    n  = len(h)
    support, resistance = [], []

    for i in range(window, n - window):
        if all(h[i] >= h[i - j] for j in range(1, window + 1)) and \
           all(h[i] >= h[i + j] for j in range(1, window + 1)):
            resistance.append(round(float(h[i]), 2))
        if all(lv[i] <= lv[i - j] for j in range(1, window + 1)) and \
           all(lv[i] <= lv[i + j] for j in range(1, window + 1)):
            support.append(round(float(lv[i]), 2))

    def dedup(levels: list) -> list:
        out: list[float] = []
        for lv_ in sorted(set(levels)):
            if not out or abs(lv_ - out[-1]) / out[-1] > 0.01:
                out.append(lv_)
        return out

    return dedup(support), dedup(resistance)


# ── Trend Detection ───────────────────────────────────────────────────────────

def detect_trend(df: pd.DataFrame) -> str:
    c   = df["Close"].values
    sma = df["SMA20"].dropna().values
    if len(sma) < 2:
        return "Neutral"

    sma_slope   = (sma[-1] - sma[0]) / sma[0] * 100
    above_sma   = c[-1] > sma[-1]

    h5 = df["High"].values[-5:]
    l5 = df["Low"].values[-5:]
    higher_highs = all(h5[i] >= h5[i - 1] for i in range(1, len(h5)))
    higher_lows  = all(l5[i] >= l5[i - 1] for i in range(1, len(l5)))
    lower_lows   = all(l5[i] <= l5[i - 1] for i in range(1, len(l5)))

    if sma_slope > 1.5 and above_sma and (higher_highs or higher_lows):
        return "Bullish"
    if sma_slope < -1.5 and not above_sma and lower_lows:
        return "Bearish"
    return "Neutral"


# ── Chart ─────────────────────────────────────────────────────────────────────

def plot_chart(
    df: pd.DataFrame,
    patterns: list,
    support: list,
    resistance: list,
    symbol: str,
) -> go.Figure:
    display = df.tail(20)

    fig = make_subplots(
        rows=2, cols=1,
        shared_xaxes=True,
        row_heights=[0.75, 0.25],
        vertical_spacing=0.02,
        subplot_titles=(f"{symbol} — Last 20 Sessions", "Volume"),
    )

    # Candlestick
    fig.add_trace(
        go.Candlestick(
            x=display.index,
            open=display["Open"], high=display["High"],
            low=display["Low"],   close=display["Close"],
            name=symbol,
            increasing_line_color=BULL_COLOR, increasing_fillcolor=BULL_COLOR,
            decreasing_line_color=BEAR_COLOR, decreasing_fillcolor=BEAR_COLOR,
            line=dict(width=1),
        ),
        row=1, col=1,
    )

    # 20 SMA
    fig.add_trace(
        go.Scatter(
            x=display.index, y=display["SMA20"],
            name="20 SMA",
            line=dict(color="orange", width=1.5, dash="dot"),
            hovertemplate="SMA20: ₹%{y:,.2f}<extra></extra>",
        ),
        row=1, col=1,
    )

    # Volume bars
    vol_colors = [
        BULL_COLOR if display["Close"].iloc[i] >= display["Open"].iloc[i] else BEAR_COLOR
        for i in range(len(display))
    ]
    fig.add_trace(
        go.Bar(
            x=display.index, y=display["Volume"],
            name="Volume", marker_color=vol_colors, opacity=0.55,
            hovertemplate="%{x|%d %b}<br>Vol: %{y:,.0f}<extra></extra>",
        ),
        row=2, col=1,
    )

    # Support lines
    for s in support:
        fig.add_hline(
            y=s, line=dict(color=BULL_COLOR, width=1, dash="dash"),
            annotation_text=f" S ₹{s:,.0f}", annotation_font_color=BULL_COLOR,
            annotation_position="left", row=1, col=1,
        )

    # Resistance lines
    for r in resistance:
        fig.add_hline(
            y=r, line=dict(color=BEAR_COLOR, width=1, dash="dash"),
            annotation_text=f" R ₹{r:,.0f}", annotation_font_color=BEAR_COLOR,
            annotation_position="left", row=1, col=1,
        )

    # Pattern annotations
    type_color = {"bullish": BULL_COLOR, "bearish": BEAR_COLOR, "indecision": NEUT_COLOR}
    for p in patterns:
        idx = p["idx"]
        if idx >= len(display):
            continue
        x_val   = display.index[idx]
        is_above = p["pos"] == "above"
        y_val   = float(display["High"].iloc[idx]) * 1.006 if is_above else float(display["Low"].iloc[idx]) * 0.994
        ay      = -38 if is_above else 38
        color   = type_color[p["type"]]

        fig.add_annotation(
            x=x_val, y=y_val,
            text=p["name"],
            showarrow=True,
            arrowhead=2, arrowsize=1.2, arrowwidth=1.5, arrowcolor=color,
            ax=0, ay=ay,
            font=dict(color=color, size=9, family="Arial"),
            bgcolor="rgba(14,17,23,0.82)",
            bordercolor=color, borderwidth=1, borderpad=3,
            row=1, col=1,
        )

    fig.update_layout(
        height=580,
        plot_bgcolor=BG_COLOR,
        paper_bgcolor=BG_COLOR,
        font=dict(color="#e0e0e0", family="Arial"),
        xaxis_rangeslider_visible=False,
        hovermode="x unified",
        legend=dict(
            bgcolor="rgba(14,17,23,0.7)", bordercolor="#333",
            borderwidth=1, font=dict(size=11),
        ),
        margin=dict(l=10, r=10, t=40, b=10),
    )
    fig.update_xaxes(gridcolor="#1e2130", showgrid=True, zeroline=False)
    fig.update_yaxes(gridcolor="#1e2130", showgrid=True, zeroline=False)
    fig.update_xaxes(showticklabels=True, row=2, col=1)

    return fig


# ── Summary ───────────────────────────────────────────────────────────────────

def build_summary(df: pd.DataFrame, trend: str, patterns: list, symbol: str) -> str:
    display = df.tail(20)
    last    = display["Close"].iloc[-1]
    prev    = display["Close"].iloc[-2]
    chg_pct = (last - prev) / prev * 100
    w5_chg  = (last - display["Close"].iloc[-5]) / display["Close"].iloc[-5] * 100
    sma     = display["SMA20"].iloc[-1]
    sma_rel = "above" if (not pd.isna(sma) and last > sma) else "below"

    recent_names = list(dict.fromkeys(p["name"] for p in patterns[-3:])) if patterns else []
    pat_str = ", ".join(recent_names) if recent_names else "no classical pattern"

    direction = "gaining" if chg_pct > 0 else "losing"
    w5_dir    = "up" if w5_chg > 0 else "down"

    return (
        f"**{symbol}** is in a **{trend.lower()} trend**, trading {sma_rel} its 20-session SMA "
        f"(₹{sma:,.2f}). The stock is {direction} {abs(chg_pct):.2f}% today at ₹{last:,.2f}, "
        f"{w5_dir} {abs(w5_chg):.2f}% over the past 5 sessions. "
        f"Recent candlestick signal(s): **{pat_str}**. "
        + (
            "Price structure shows sustained buying interest above the moving average, "
            "suggesting bulls remain in control."
            if trend == "Bullish" else
            "Price structure reflects persistent selling pressure below the moving average, "
            "indicating bears are in control."
            if trend == "Bearish" else
            "Price action is consolidating without a clear directional bias — "
            "wait for a decisive break above resistance or below support."
        )
    )


# ── Trade Outlook ─────────────────────────────────────────────────────────────

def build_outlook(df: pd.DataFrame, support: list, resistance: list) -> dict:
    last        = float(df["Close"].iloc[-1])
    nearest_res = min((r for r in resistance if r > last), default=round(last * 1.03, 2))
    nearest_sup = max((s for s in support   if s < last), default=round(last * 0.97, 2))

    return {
        "bullish": {
            "condition": f"Break and sustained close above ₹{nearest_res:,.2f}",
            "target":    f"₹{nearest_res * 1.03:,.2f} – ₹{nearest_res * 1.06:,.2f}",
            "stop":      f"₹{nearest_sup:,.2f}",
        },
        "bearish": {
            "condition": f"Break below ₹{nearest_sup:,.2f} on above-average volume",
            "target":    f"₹{nearest_sup * 0.97:,.2f} – ₹{nearest_sup * 0.94:,.2f}",
            "stop":      f"₹{nearest_res:,.2f}",
        },
    }


# ── UI Helpers ────────────────────────────────────────────────────────────────

def _card(content: str, border_color: str) -> None:
    st.markdown(
        f"<div style='background:{CARD_BG};padding:16px 20px;border-radius:8px;"
        f"border-left:4px solid {border_color};color:#e0e0e0;line-height:1.75'>"
        f"{content}</div>",
        unsafe_allow_html=True,
    )


def _badge(label: str, color: str) -> None:
    st.markdown(
        f"<span style='display:inline-block;padding:5px 16px;border-radius:20px;"
        f"background:{color};color:white;font-weight:600;font-size:15px'>{label}</span>",
        unsafe_allow_html=True,
    )


# ── Main ──────────────────────────────────────────────────────────────────────

def main() -> None:
    st.set_page_config(
        page_title="Candlestick Analysis — India Stocks",
        layout="wide",
        page_icon="📈",
    )

    st.title("📈 India Stock — Candlestick Analysis Dashboard")
    st.markdown(
        "<p style='color:#888;margin-top:-12px'>20-session chart · Pattern detection · "
        "Support/Resistance · Trade outlook</p>",
        unsafe_allow_html=True,
    )

    # ── Controls ──────────────────────────────────────────────────────────
    c1, c2, c3, c4 = st.columns([3, 2, 1, 1])
    with c1:
        symbol = st.selectbox("NSE/BSE Stock", NIFTY50_SYMBOLS, index=NIFTY50_SYMBOLS.index("RELIANCE"))
    with c2:
        custom = st.text_input("Or type any symbol", placeholder="e.g. KPITTECH, CDSL")
    with c3:
        exchange = st.selectbox("Exchange", ["NSE", "BSE"])
    with c4:
        st.markdown("<br>", unsafe_allow_html=True)
        analyse = st.button("Analyse", type="primary", use_container_width=True)

    if custom.strip():
        symbol = custom.strip().upper()

    if not analyse:
        st.info("Select a stock and click **Analyse** to load the dashboard.")
        return

    # ── Fetch ─────────────────────────────────────────────────────────────
    with st.spinner(f"Loading {symbol} data…"):
        df_full = fetch_data(symbol, exchange)

    if df_full.empty or len(df_full) < 5:
        st.error(f"No data found for **{symbol}** on {exchange}. Check the symbol and try again.")
        return

    display_df = df_full.tail(20)

    patterns = detect_patterns(display_df)
    sup, res = compute_support_resistance(df_full)        # full 3-mo for better levels
    trend    = detect_trend(display_df)
    summary  = build_summary(df_full, trend, patterns, symbol)
    outlook  = build_outlook(display_df, sup, res)
    fig      = plot_chart(df_full, patterns, sup, res, symbol)

    # ── Metrics row ───────────────────────────────────────────────────────
    last   = float(display_df["Close"].iloc[-1])
    prev   = float(display_df["Close"].iloc[-2])
    chg    = last - prev
    chg_p  = chg / prev * 100
    hi20   = float(display_df["High"].max())
    lo20   = float(display_df["Low"].min())
    vol    = int(display_df["Volume"].iloc[-1])
    sma_v  = display_df["SMA20"].iloc[-1]

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Price (₹)", f"₹{last:,.2f}",   f"{chg_p:+.2f}%")
    m2.metric("Change",    f"₹{chg:+.2f}")
    m3.metric("20-Sess High", f"₹{hi20:,.2f}")
    m4.metric("20-Sess Low",  f"₹{lo20:,.2f}")
    m5.metric("Volume",    f"{vol:,}")

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Trend badge ───────────────────────────────────────────────────────
    trend_color = {"Bullish": BULL_COLOR, "Bearish": BEAR_COLOR, "Neutral": NEUT_COLOR}[trend]
    _badge(f"Trend: {trend}", trend_color)
    if not pd.isna(sma_v):
        sma_pos   = "above" if last > sma_v else "below"
        sma_color = BULL_COLOR if last > sma_v else BEAR_COLOR
        st.markdown(
            f"<span style='color:{sma_color};font-size:14px;margin-left:10px'>"
            f"Price {sma_pos} 20 SMA (₹{sma_v:,.2f})</span>",
            unsafe_allow_html=True,
        )

    st.markdown("<br>", unsafe_allow_html=True)

    # ── Summary ───────────────────────────────────────────────────────────
    st.subheader("Market Summary")
    _card(summary, trend_color)

    # ── Chart ─────────────────────────────────────────────────────────────
    st.subheader("Candlestick Chart")
    st.plotly_chart(fig, use_container_width=True)

    # ── Detected Patterns ─────────────────────────────────────────────────
    st.subheader("Detected Patterns")
    if patterns:
        type_color = {"bullish": BULL_COLOR, "bearish": BEAR_COLOR, "indecision": NEUT_COLOR}
        cols = st.columns(min(len(patterns), 5))
        for idx, p in enumerate(patterns):
            col   = type_color[p["type"]]
            label = {"bullish": "Bullish", "bearish": "Bearish", "indecision": "Indecision"}[p["type"]]
            date_str = display_df.index[p["idx"]].strftime("%d %b")
            cols[idx % 5].markdown(
                f"<div style='background:{CARD_BG};padding:10px 14px;border-radius:6px;"
                f"border-left:3px solid {col};margin-bottom:8px'>"
                f"<b style='color:{col}'>{p['name']}</b><br>"
                f"<small style='color:#999'>{label} · {date_str}</small></div>",
                unsafe_allow_html=True,
            )
    else:
        st.markdown("<span style='color:#888'>No classical patterns detected in the last 20 sessions.</span>",
                    unsafe_allow_html=True)

    # ── Key Levels ────────────────────────────────────────────────────────
    st.subheader("Key Levels")
    lc, rc = st.columns(2)
    with lc:
        st.markdown(f"**Support**")
        if sup:
            for s in sorted(sup, reverse=True)[:4]:
                dist = (last - s) / last * 100
                st.markdown(
                    f"<span style='color:{BULL_COLOR}'>▶ ₹{s:,.2f}</span>"
                    f"<span style='color:#666;font-size:12px'> ({dist:.1f}% below)</span>",
                    unsafe_allow_html=True,
                )
        else:
            st.markdown("<span style='color:#888'>No swing lows identified.</span>", unsafe_allow_html=True)
    with rc:
        st.markdown(f"**Resistance**")
        if res:
            for r in sorted(res)[:4]:
                dist = (r - last) / last * 100
                st.markdown(
                    f"<span style='color:{BEAR_COLOR}'>▶ ₹{r:,.2f}</span>"
                    f"<span style='color:#666;font-size:12px'> ({dist:.1f}% above)</span>",
                    unsafe_allow_html=True,
                )
        else:
            st.markdown("<span style='color:#888'>No swing highs identified.</span>", unsafe_allow_html=True)

    # ── Trade Outlook ─────────────────────────────────────────────────────
    st.subheader("Trade Outlook")
    bull_col, bear_col = st.columns(2)

    with bull_col:
        st.markdown(
            f"<div style='background:#0a1f14;padding:18px;border-radius:8px;"
            f"border:1px solid {BULL_COLOR}'>"
            f"<h4 style='color:{BULL_COLOR};margin:0 0 10px'>🟢 Bullish Scenario</h4>"
            f"<b>Breakout condition:</b><br>{outlook['bullish']['condition']}<br><br>"
            f"<b>Price target:</b> {outlook['bullish']['target']}<br>"
            f"<b>Stop-loss:</b> {outlook['bullish']['stop']}"
            f"</div>",
            unsafe_allow_html=True,
        )

    with bear_col:
        st.markdown(
            f"<div style='background:#1f0a0a;padding:18px;border-radius:8px;"
            f"border:1px solid {BEAR_COLOR}'>"
            f"<h4 style='color:{BEAR_COLOR};margin:0 0 10px'>🔴 Bearish Scenario</h4>"
            f"<b>Breakdown condition:</b><br>{outlook['bearish']['condition']}<br><br>"
            f"<b>Price target:</b> {outlook['bearish']['target']}<br>"
            f"<b>Stop-loss:</b> {outlook['bearish']['stop']}"
            f"</div>",
            unsafe_allow_html=True,
        )

    # ── Disclaimer ────────────────────────────────────────────────────────
    st.markdown("<br>", unsafe_allow_html=True)
    st.markdown(
        "<hr style='border-color:#222'>"
        "<small style='color:#555'>⚠️ For educational purposes only. Not financial advice. "
        "Past patterns do not guarantee future price movements. "
        "Consult a SEBI-registered investment advisor before making any investment decisions. "
        "Data sourced from Yahoo Finance — may be delayed up to 15 minutes during market hours.</small>",
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()
