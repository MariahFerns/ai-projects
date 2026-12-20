# Real-Time Payment Fraud Monitoring
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/fraud-monitoring.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/fraud-monitoring.yml)

A Streamlit dashboard that streams payment transactions through a LangGraph workflow. Each transaction gets a fraud score, risk is set to LOW, MEDIUM or HIGH, and high-risk payments are flagged for human review. An LLM (`openai/gpt-oss-120b` on Groq) explains any transaction when you click **Explain**.

![Dashboard after processing the 20 sample transactions: totals, high-risk alerts and the live list](screenshots/dashboard.png)

![Explain on a high-risk transfer: summary, key signals and the recommended action](screenshots/explain.png)

*Screenshots from `app3.py` with [sample_fraud_transactions.csv](sample_fraud_transactions.csv), which is made-up data.*

There are three versions, each building on the previous one:

| File | Adds |
|---|---|
| [app.py](app.py) | Basic version. A "Start Live Stream" toggle generates 10 random sample transactions. |
| [app2.py](app2.py) | Real data and RAG. Load transactions from a CSV or from an HTML table on a web page, then step through one at a time or process them all. Every row is embedded into Chroma, and similar rows are added to the LLM explanation. |
| [app3.py](app3.py) | LangSmith tracing for every LLM and graph call (project `RTMS`). |

## Impact

**Measured** (the 20 sample transactions, processed in order as **Process All** does):
- **10 of 20 cleared as LOW (50%), 5 MEDIUM, 5 HIGH.** A person reviews 5 transactions instead of 20: **75% fewer manual reviews**.
- **The 5 escalated transactions carry 72% of the money** (13.5 lakh of 18.75 lakh INR), so review time goes where the exposure is.
- **One click explains any transaction** in plain words, with similar past transactions as context (RAG).
- **Quality:** 20 tests of the scoring rules run in CI on every push.
- **Not measured:** the sample has no fraud labels, so detection accuracy (how many frauds are caught or missed) isn't claimed.

**Estimated time saved** (from the assumptions below; put in your own numbers):

| | Every transaction reviewed by hand | Only HIGH reviewed (a quarter, as in the sample) |
|---|---|---|
| 1,000 transactions, ~3 min each | ~50 hours | ~12.5 hours |

About **37 analyst hours saved per 1,000 transactions (75%)**.

## How it works

```
rag ──► process ──► hitl (if HIGH) ──► END
                └──► END (otherwise)
```

(`app.py` has no `rag` node.)

- **rag**: finds the 3 most similar loaded rows (all-MiniLM-L6-v2 embeddings, in-memory Chroma).
- **process**: reads the first number in the text as the amount and scores it (the rules are in [fraud_rules.py](fraud_rules.py), shared by all three versions):

  | Signal | Points |
  |---|---|
  | Amount over 100,000 | +50 |
  | Amount over 50,000 | +30 |
  | Text contains "offshore" or "unknown" | +40 |
  | No previous transactions (new user) | +20 |
  | 2 or more previous transactions | +5 |

  The score is capped at 100. Risk is **HIGH** above 80, **MEDIUM** from 40 to 80, and **LOW** below 40.
- **hitl**: sets an "Escalate to human for fraud review" alert on HIGH-risk transactions.

The dashboard shows total volume, high and medium risk counts, the latest high-risk alerts, and the live transaction list.

## Setup

```powershell
pip install -r requirements.txt
```

Copy `.env.example` to `.env` and fill in the keys. The apps read them from there; `.env` is never committed.

| Variable | Used by |
|---|---|
| `GROQ_API_KEY` | All versions. Get one at <https://console.groq.com/keys>. Without it the dashboard still scores transactions, and **Explain** says the LLM isn't configured. |
| `LANGCHAIN_API_KEY` | `app3.py` only (LangSmith). Without it `app3.py` runs without tracing. |

## Run

```powershell
streamlit run app3.py
```

Pick **CSV** in the sidebar and upload [sample_fraud_transactions.csv](sample_fraud_transactions.csv). It has columns `txn_id, timestamp, customer, merchant, location, channel, description`. If a `description` column exists, it is used as the transaction text; otherwise all columns are joined together.

The first run downloads the sentence-transformers embedding model.

## Tests

```powershell
pip install pytest
python -m pytest -q tests
```

The tests cover the scoring rules in `fraud_rules.py`: reading the amount, each band and signal, the cap at 100, the risk thresholds at their edges, and the expected risk for rows of the sample CSV. They need no API key. CI runs them on every push that touches this folder ([`fraud-monitoring.yml`](../.github/workflows/fraud-monitoring.yml)), after a lint that fails only on real errors.

## Known issues

- In `app.py`, `route()` returns `"HITL"` but the edge map uses `"hitl"`, so a HIGH-risk transaction raises an error. `app2.py` and `app3.py` fix this.
- The keyword list has a typo, `"cryto"`, so transactions that mention "crypto" don't get the +40.
- In the "Explain" output, a click only shows the explanation until the page reruns. It is saved in session state but not displayed again.

## Notes: making RAG useful

Right now RAG in `app2.py` does very little. It only adds context to the LLM explanation and has no effect on the fraud decision.

### What it does now

When a CSV or web table loads, every row is embedded and stored in Chroma. For each transaction, `node_rag` looks up the 3 most similar rows and stores them in `retrieved_context`. That text is used in one place: the "Similar Transactions" section of the prompt when you click **Explain**.

### How to make RAG useful here

RAG pays off when it retrieves knowledge the transaction doesn't already contain:

- **Labelled past cases** (most useful). Index historical transactions marked fraud or legit. Then retrieval can say "3 similar past transactions were confirmed fraud." The LLM can explain that, and you can feed it into the score, for example +20 if most neighbours were fraud.
- **Fraud rules and policy documents.** Index AML guidelines, internal fraud playbooks, merchant blacklists or known scam patterns. The explanation can then cite why something is suspicious ("matches the offshore-transfer pattern in policy section 4.2"), not just restate the score. Long documents like these are where `RecursiveCharacterTextSplitter` fits.
