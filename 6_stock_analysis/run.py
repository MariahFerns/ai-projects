from agent import answer_question

def run(label: str, question: str) -> None:
    print(f"\n{'='*70}")
    print(f"SCENARIO: {label}")
    print(f"Q: {question}")
    print('='*70)
    print(answer_question(question))


# # ── 1. Market status & datetime ───────────────────────────────────────────
# run("Market status / IST datetime",
#     "Is NSE open right now? What time is it in India?")

# # ── 2. Stock quote ────────────────────────────────────────────────────────
# run("Stock quote — large cap (HDFC Bank)",
#     "What is the current price of HDFC Bank?")

# # ── 3. Stock quote — BSE exchange ─────────────────────────────────────────
# run("Stock quote — BSE exchange (Reliance)",
#     "What is the Reliance Industries share price on BSE?")

# # ── 4. Index value — Nifty 50 ─────────────────────────────────────────────
# run("Index value — Nifty 50",
#     "What is the current Nifty 50 value?")

# # ── 5. Index value — Sensex ───────────────────────────────────────────────
# run("Index value — Sensex",
#     "Where is the Sensex trading right now?")

# # ── 6. Index value — sectoral ─────────────────────────────────────────────
# run("Index value — Nifty Bank",
#     "What is Nifty Bank trading at today?")

# ── 7. Top gainers (MCP server) ───────────────────────────────────────────
run("Top gainers — Nifty 50",
    "Top 5 Nifty 50 gainers today")

# # ── 8. Top losers (MCP server) ────────────────────────────────────────────
# run("Top losers — Nifty 50",
#     "What are the biggest losers on NSE today?")

# # ── 9. Sector performance ─────────────────────────────────────────────────
# run("Sector performance",
#     "How are all sectors performing today? Which is the best and worst?")

# # ── 10. FII / DII activity ───────────────────────────────────────────────
# run("FII/DII activity",
#     "Are FIIs buying or selling today? What about DIIs?")

# # ── 11. IPO calendar ─────────────────────────────────────────────────────
# run("IPO calendar",
#     "What IPOs are opening this week on NSE?")

# # ── 12. Mutual funds ─────────────────────────────────────────────────────
# run("Mutual funds — top large-cap",
#     "Which large-cap mutual funds have the best 1-year returns right now?")

# # ── 13. Fundamental analysis — blue chip ─────────────────────────────────
# run("Fundamentals — blue chip (TCS)",
#     "What are the fundamentals of TCS? Is it overvalued?")

# # ── 14. Hype detection — high P/E stock ──────────────────────────────────
# run("Hype detection — potential hype stock",
#     "Is Bajaj Finance stock hyped or is it backed by fundamentals?")

# # ── 15. Hidden gems / lesser-known stock discovery ───────────────────────
# run("Hidden gems — midcap discovery",
#     "Suggest some fundamentally strong midcap Indian stocks that are not "
#     "in Nifty 50 and are not widely covered")

# # ── 16. Undervalued stock research ───────────────────────────────────────
# run("Undervalued stock research",
#     "Find undervalued IT sector stocks on NSE with low debt and good ROE")

# # ── 17. Unknown / invalid symbol (error handling) ────────────────────────
# run("Error handling — invalid symbol",
#     "What is the stock price of XYZFAKE123 on NSE?")

# # ── 18. Web search fallback ──────────────────────────────────────────────
# run("Web search fallback — general research",
#     "What is the current repo rate set by RBI and how does it affect "
#     "Indian bank stocks?")
