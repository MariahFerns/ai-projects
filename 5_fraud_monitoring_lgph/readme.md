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
- **Quality:** 26 tests (the scoring rules and the evaluation script) and the rules evaluation run in CI on every push.

**Evaluated** on 60 labelled transactions (24 fraud, 36 genuine; see [Evaluation](#evaluation)):
- **Every escalation was a real fraud: precision 100%, 0 false alarms.** But only **4 of 24 frauds reached HIGH (recall 17%)**, carrying 28% of the fraud value. With MEDIUM counted too, half the frauds are flagged (recall 50%, precision 67%).
- **The Explain button's recommended action matched the risk level in 12 of 12 answers**, with all three sections every time (median 0.8 s on Groq).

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

## Evaluation

The tests check that the rules do what they say. The evaluation checks whether what they say catches fraud.

[eval/labelled_transactions.csv](eval/labelled_transactions.csv) has 60 made-up transactions: 36 genuine (everyday spends, large genuine purchases, two genuine ones with a "risky" word in them) and 24 fraud across 7 common patterns. Each was labelled by the pattern it was written to show, before the rules were run on it. Some patterns are ones the rules were never written for, because a real stream has them too. The script replays them in order, as **Process All** does.

```powershell
python eval/evaluate.py          # the rules: no key, no network (CI runs this too)
python eval/evaluate.py --llm    # also checks 12 Explain answers (4 per risk level); needs GROQ_API_KEY
```

Results from the last run ([eval/results.json](eval/results.json)):

| Metric | Result |
|---|---|
| Amount read correctly | 57 of 60 (95%) |
| Escalated to a person (HIGH): precision / recall | **100% / 17%** (4 caught, 20 missed, 0 false alarms) |
| Flagged MEDIUM or HIGH: precision / recall | 67% / 50% (6 genuine transactions flagged) |
| Share of fraud value escalated | 28% |
| Explain: recommended action matches the risk level | 12 of 12 (100%) |
| Explain: has summary, key signals and recommended action | 12 of 12 (100%) |

By fraud pattern (HIGH / MEDIUM or HIGH):

| Pattern | HIGH | MEDIUM or HIGH |
|---|---|---|
| Offshore or unknown wire | 4 of 7 | 7 of 7 |
| Account takeover (large spend, new device or city) | 0 of 2 | 2 of 2 |
| Card testing (₹1-10 charges) | 0 of 4 | 2 of 4 |
| Social engineering (gift cards, KYC links, parcel fees) | 0 of 6 | 1 of 6 |
| Crypto investment scam | 0 of 3 | 0 of 3 |
| Mule / new-beneficiary transfer | 0 of 2 | 0 of 2 |

What the misses come from:
- **HIGH needs a risky word and an amount over ₹1 lakh together** (40 + 50 = 90). A risky word without a ₹1 lakh+ amount tops out at 75 and a large amount without a risky word at 70, so a ₹95,000 transfer to an "Offshore Crypto Wallet" stays MEDIUM.
- **"crypto" is never matched**, because the keyword list says `"cryto"` (see Known issues): all 3 crypto scams scored LOW.
- **Indian-style amounts like "2,40,000" are read as 2**, so the large-amount points are lost. "Payment for 3 movie tickets of 900 INR" is read as ₹3, harmless there but the same flaw.
- **Patterns with no keyword** (social engineering, mule transfers, card testing) have no rule at all. Catching them needs signals the text doesn't carry: a new device, a beneficiary added minutes ago, many small charges in a row.

The Explain button follows the risk level it's given: for a missed fraud scored LOW it says "approve". It explains the rules' verdict well. It isn't a second check.

Limits: 60 transactions is a small set, and 40% fraud is far more than a real stream (well under 1%), so precision here is higher than it would be in production. The explanation check reads the recommended action for the expected words (approve / review / escalate, ignoring "no escalation required"). It doesn't judge whether the reasons given are right.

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
