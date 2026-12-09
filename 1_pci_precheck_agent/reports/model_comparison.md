# GPT-OSS 120B vs Qwen 3.8 27B on the precheck samples

Measured 2026-12-03 with `scripts/run_samples.py`. Same retrieval (MMR, top 3), same prompts, temperature 0, max 2000 tokens, 2 checks in parallel, both on Groq.

## What ran

| | GPT-OSS 120B (`openai/gpt-oss-120b`, the default) | Qwen 3.8 27B (`qwen/qwen3.8-27b`) |
|---|---|---|
| Samples finished | All 15 (13 files + 2 packages), 65 checks | The first 9 files (40 checks), then stopped |
| Why it stopped | — | Groq's daily limit for this model on this key: **200,000 tokens a day** (on-demand tier). The 250K tokens a minute on Groq's model page is a paid tier this key isn't on |

## The 9 samples both models finished (40 checks)

| | GPT-OSS 120B | Qwen 3.8 27B |
|---|---|---|
| Document type right | 9 / 9 | 9 / 9 |
| Verdicts right | **39 / 40 (98%)** | **37 / 39 (95%)**; 1 check hit the daily limit and couldn't run |
| Its wrong verdicts | SAT-01 on `sat_records.docx` (a retrieval miss: the right passage wasn't in the top 3) | the same SAT-01, plus **IRP-02** on `irp_no_roles.docx`: judged the containment steps too generic for "step-by-step", a stricter reading than the answer key |
| `tool_use_failed` retries | 0 (whole run) | not recorded (the run crashed before its report) |
| Tokens | 145,440 for **all 65 checks** (113k in, 32k out): about **2.2k per check** | about **170k for 40 checks**: about **4.3k per check**, roughly twice GPT-OSS. An estimate: the crashed run couldn't write its own count, so it's Groq's daily total minus today's vision calls |

## GPT-OSS on everything (the new baseline, `reports/run_samples_fastembed.json`)

- **Overall:** 15 documents, 65 checks; document type 100%, verdicts **94%** (61 / 65), retrieval **94%**.
- **By group:**

  | Group | Documents | Checks | Verdicts |
  |---|---|---|---|
  | Pictures | 4 | 20 | 85% |
  | Firewall checks | 2 | 12 | 92% |
  | Packages | 2 | 10 | 90% |

- **Cost of the run:**
  - 108 LLM calls;
  - 19 rate-limit waits (157 s);
  - 19 min wall-clock, 16 min without the waits.
- **The four misses:**
  - **SAT-01** on `sat_records.docx`: retrieval miss.
  - **FW-04** on `fw_rules_good.png` → insufficient. The chunker split the rule table mid-row, so rule 40's comment sat in another chunk. The model rightly said it couldn't see it.
  - **GEN-DATE** on `approval_photo.jpg` → insufficient. The model answered pass but left the quote empty, and the quote check sent it to a person.
  - **GEN-APPROVAL** in the photo package → insufficient. Retrieval returned the Word file's "filed separately" passage, not the photo's approval line.

All three picture misses are fixed in code since this run, and tested without the LLM:
- overlap where an item is split;
- excerpts in document order;
- a repair call for a pass without a quote;
- every file of a package seen.

The reasons are in README *Images*.

## GPT-OSS after the picture fixes (2026-12-04)

- **Overall:** verdicts **92%** (60 / 65), retrieval **95%**. Pictures 90% (18 / 20), firewall 83% (10 / 12), packages 100% (10 / 10).
- **The three targeted misses pass:** FW-04, GEN-DATE on `approval_photo.jpg` and GEN-APPROVAL in the photo package.
- **New misses, none from the fixes:**
  - GEN-DATE on `sat_records.docx` and `pentest_report.pdf`: the date chunk is never retrieved (the same three chunks in every run). The earlier passes rested on weak evidence.
  - FW-01 and FW-05 on `fw_rules_good.png`: quotes without the OCR row numbers, refused by the quote check.
- **SAT-01:** still a retrieval miss.
- **Cost** (from the `llm_calls` table, priced from `llm_prices`):

  | Model | Calls | Tokens | Cost | Effective $/M |
  |---|---|---|---|---|
  | GPT-OSS 120B (reviewing) | 129 (19 rate-limit retries) | 150.7k (114k in, 37k out) | $0.064 | $0.42 |
  | Qwen 3.8 27B (vision step, 4 pictures) | 4 | 9.5k | $0.011 | $1.14 |

  About 2.3k GPT-OSS tokens per check, as before.

## Qwen's half: pictures and firewall checks (2026-12-07)

The 4 samples Qwen didn't reach on 2026-12-03 (`fw_rules_good.png`, `fw_rules_weak.png`, `approval_photo.jpg`, the photo package: 20 checks). They ran with today's setup (hybrid search, all the picture fixes), so the comparison is with GPT-OSS's run on 2026-12-06 under the same setup, not with the MMR numbers above.

| | GPT-OSS 120B (2026-12-06) | Qwen 3.8 27B (2026-12-07) |
|---|---|---|
| Verdicts right | **20 / 20** | **20 / 20** (no verdict differs) |
| Retrieval hit | 100% | 100% |
| Tokens | about 2.3k per check | 56.8k for 20 checks (51.6k in, 5.3k out), about **2.8k per check**; this includes the 4 vision calls, which Qwen makes in both setups |
| `tool_use_failed` retries | 0 (whole run) | **10** in 35 calls |
| Rate-limit waits | — | 9 (104 s); 10 min wall-clock |

`reports/run_samples_fastembed_qwen-qwen3.8-27b_subset.json`.

## Conclusion

- **Keep GPT-OSS 120B as the default.** On the shared 40 checks it was at least as accurate (98% vs 95%) for about half the tokens. On this key that also means about twice as many reviews a day before the 200k daily limit.
- **Use Qwen for what only it does:** reading pictures (the vision step). Its tokens are spent where they add something GPT-OSS can't.
- **The pictures and firewall checks don't change this** (2026-12-07): Qwen matches GPT-OSS on all 20, but with 10 `tool_use_failed` retries where GPT-OSS had none, and more tokens per check. Accuracy is a tie there; reliability and cost still favour GPT-OSS.
- **Caveats:** 40 + 20 checks is a small sample, so one verdict is 2.5 to 5 points. Qwen's IRP-02 call is defensible, not plainly wrong. The two halves ran under different retrieval setups (MMR, then hybrid), so they aren't one combined score.
