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
- **12 of 20 cleared as LOW (60%), 2 MEDIUM, 6 HIGH.** A person reviews 6 transactions instead of 20: **70% fewer manual reviews**.
- **The 6 escalated transactions carry 72% of the money** (13.6 lakh of 18.75 lakh INR), so review time goes where the exposure is.
- **One click explains any transaction** in plain words, with similar past transactions as context (RAG).
- **Quality:** 41 tests (the scoring rules and the evaluation script) and the rules evaluation run in CI on every push.

**Evaluated** on labelled transactions (see [Evaluation](#evaluation)):
- **Every fraud is now flagged MEDIUM or HIGH, and every escalation is a real fraud**, on both the 60-transaction set and a 40-transaction held-out set written before the rules changed. The first version flagged half the frauds and escalated 17%.
- **Escalations (HIGH) went from 4 of 24 frauds to 17 of 24** (71%, carrying 86% of the fraud value), still with **0 false alarms**. On the held-out set, 5 of 16 reach HIGH (31%) and the other 11 are flagged MEDIUM.
- **The Explain button's recommended action matched the risk level in 12 of 12 answers**, with all three sections every time (median 0.8 s on Groq).

**Estimated time saved** (from the assumptions below; put in your own numbers):

| | Every transaction reviewed by hand | Only HIGH reviewed (30%, as in the sample) |
|---|---|---|
| 1,000 transactions, ~3 min each | ~50 hours | ~15 hours |

About **35 analyst hours saved per 1,000 transactions (70%)**.

## How it works

```
rag ──► process ──► hitl (if HIGH) ──► END
                └──► END (otherwise)
```

(`app.py` has no `rag` node.)

- **rag**: finds the 3 most similar loaded rows (all-MiniLM-L6-v2 embeddings, in-memory Chroma).
- **process**: reads the amount (the number next to INR, Rs or ₹, Indian grouping like "2,40,000" included) and scores it (the rules are in [fraud_rules.py](fraud_rules.py), shared by all three versions):

  | Signal | Points |
  |---|---|
  | Amount over 1 lakh | +50 with another signal, +30 on its own |
  | Amount over 50,000 | +30 |
  | Micro charge of ₹10 or less (card testing) | +45 |
  | Risky or unknown destination ("offshore", "unknown", "overseas", "shell company") | +40 |
  | Crypto ("crypto", "bitcoin", "USDT", "Binance", "P2P") | +40 |
  | Scam cues (someone "claiming to be" staff, lottery or prize, KYC, customs fee, remote access, task jobs, guaranteed returns, digital arrest, gift cards, Telegram/WhatsApp tips, collect requests) | +45 each, up to two |
  | Account takeover (new or unrecognised device, password reset, SIM swap, "never used") | +35 |
  | New beneficiary or payee | +35 |
  | Odd hour (midnight to 4 AM) | +15 |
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

The rules were then rewritten using what this set showed, so it's no longer a fair test of them. Before the change, a second set was written: [eval/holdout_transactions.csv](eval/holdout_transactions.csv), 40 transactions (16 fraud, 24 genuine) with different wording, including 6 genuine ones that look risky (a ₹1 card check by Netflix, a new beneficiary who is the customer's brother, a monthly Bitcoin SIP, staff gift cards). Both sets are scored on every run.

```powershell
python eval/evaluate.py          # the rules: no key, no network (CI runs this too)
python eval/evaluate.py --llm    # also checks 12 Explain answers (4 per risk level); needs GROQ_API_KEY
```

Results from the last run ([eval/results.json](eval/results.json)):

| Metric | First version (60 set) | Now (60 set) | Now (held-out 40) |
|---|---|---|---|
| Amount read correctly | 95% | 100% | 100% |
| Escalated (HIGH): precision / recall | 100% / 17% | **100% / 71%** | **100% / 31%** |
| Flagged MEDIUM or HIGH: precision / recall | 67% / 50% | 92% / **100%** | 73% / **100%** |
| Genuine transactions flagged MEDIUM or HIGH | 6 of 36 | 2 of 36 | 6 of 24 |
| Share of fraud value escalated | 28% | 86% | 71% |

The held-out column is the one to quote. Every fraud there is flagged, none wrongly escalated, but two thirds of them stop at MEDIUM, and a quarter of genuine transactions are flagged for a look.

By fraud pattern, now (HIGH / MEDIUM or HIGH; 60 set, then held-out):

| Pattern | 60 set | Held-out |
|---|---|---|
| Offshore or unknown wire | 6 of 7 / 7 of 7 | 2 of 3 / 3 of 3 |
| Account takeover (large spend, new device) | 2 of 2 / 2 of 2 | 1 of 2 / 2 of 2 |
| Card testing (₹1-10 charges) | 2 of 4 / 4 of 4 | 0 of 2 / 2 of 2 |
| Social engineering (impersonation, KYC, parcel fees, task jobs) | 5 of 6 / 6 of 6 | 1 of 5 / 5 of 5 |
| Crypto investment scam | 2 of 3 / 3 of 3 | 1 of 2 / 2 of 2 |
| Mule / new-beneficiary transfer | 0 of 2 / 2 of 2 | 0 of 2 / 2 of 2 |

What changed, from what the first run showed:
- **Amounts:** the amount is the number next to INR, Rs or ₹, with Indian grouping. "2,40,000" was read as 2 and "3 movie tickets of 900 INR" as ₹3.
- **The `"cryto"` typo is gone**, and crypto has its own keyword group.
- **New rules for the patterns that had none:** scam cues, account-takeover signs, new beneficiaries, odd hours, and micro charges for card testing.
- **A large amount on its own no longer reaches MEDIUM.** Reading Indian amounts correctly made every car, school fee and hospital bill over ₹1 lakh MEDIUM, so a large amount now counts in full only next to another signal.

What's still weak:
- **One signal means MEDIUM, not HIGH.** A scam with a single cue (a fake electricity notice, a "refund" collect request) or a lone new-beneficiary transfer is flagged but not escalated. Raising single signals to HIGH would also escalate the genuine look-alikes in the held-out set.
- **Genuine look-alikes are flagged.** All 6 risky-looking genuine transactions in the held-out set are MEDIUM. The text alone can't tell a brother from a mule; account history (the payee's age, past transfers) could.
- **Keyword rules match words, not meaning**, so new wording slips through. The held-out set catches less at HIGH (31%) than the set the rules were tuned on (71%), which is the usual gap.

The Explain button follows the risk level it's given: for a missed fraud scored LOW it says "approve". It explains the rules' verdict well. It isn't a second check. Its 12 answers were re-run on the new scores: the action matched the risk level 12 of 12 times, all three sections every time.

Limits: both sets are small and written by the same person who wrote the rules, so the held-out set is a weak hold-out (different wording, same author). 40% fraud is far more than a real stream (well under 1%), so precision here is higher than it would be in production. The explanation check reads the recommended action for the expected words (approve / review / escalate, ignoring "no escalation required"). It doesn't judge whether the reasons given are right.

## Known issues

- In `app.py`, `route()` returns `"HITL"` but the edge map uses `"hitl"`, so a HIGH-risk transaction raises an error. `app2.py` and `app3.py` fix this.
- In the "Explain" output, a click only shows the explanation until the page reruns. It is saved in session state but not displayed again.

## Notes: making RAG useful

Right now RAG in `app2.py` does very little. It only adds context to the LLM explanation and has no effect on the fraud decision.

### What it does now

When a CSV or web table loads, every row is embedded and stored in Chroma. For each transaction, `node_rag` looks up the 3 most similar rows and stores them in `retrieved_context`. That text is used in one place: the "Similar Transactions" section of the prompt when you click **Explain**.

### How to make RAG useful here

RAG pays off when it retrieves knowledge the transaction doesn't already contain:

- **Labelled past cases** (most useful). Index historical transactions marked fraud or legit. Then retrieval can say "3 similar past transactions were confirmed fraud." The LLM can explain that, and you can feed it into the score, for example +20 if most neighbours were fraud.
- **Fraud rules and policy documents.** Index AML guidelines, internal fraud playbooks, merchant blacklists or known scam patterns. The explanation can then cite why something is suspicious ("matches the offshore-transfer pattern in policy section 4.2"), not just restate the score. Long documents like these are where `RecursiveCharacterTextSplitter` fits.
