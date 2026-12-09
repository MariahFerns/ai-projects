# Stage 2: fine-tuning the embedding model

Stage 1's baseline showed that most wrong answers came from the **wrong passage being retrieved**, not from the LLM's reasoning. This stage fine-tunes the embedding model (`nomic-ai/nomic-embed-text-v1.5`) with LoRA on a golden dataset that includes **hard negatives**, then measures retrieval before and after. Results: [results.md](results.md). In short (2026-12-07): on 13 unseen documents, the answering passage comes first 92% of the time with the fine-tuned model, against 67% for base Nomic and 77% for base Nomic + BM25 (the agent's current default); in the top 3, 100% against 90% and 98%.

## Pipeline

```
generate_corpus.py    Gemini writes 30 synthetic evidence documents (5 per document type, fictional
                      companies, 5 writing styles, some checks deliberately broken, near-miss sections)
        │             -> corpus/*.docx + manifest.json (24 train, 6 test)
        ▼
build_golden.py       chunks every document with the agent's Docling chunker, then
                      - Gemini labels which chunks answer each precheck (positives) and, for training
                        documents, writes a near-miss passage per precheck (one call per document)
                      - Gemini writes 3 paraphrases of each precheck's search query (training only)
                      - hard negatives: mined (base Nomic's top wrong chunks), generated (near-misses),
                        feedback (assessor 👎 "wrong passages", 👍 rows where a wrong chunk ranked first, and 👎 whose
                        thumbs-down analysis proposed a training pair that a person approved; never demo rows)
        │             -> golden/train.jsonl, test.jsonl, review.csv
        ▼
train_lora.py         LoRA (r=16) on the attention layers, MultipleNegativesRankingLoss with hard
                      negatives, Nomic prefixes kept, 2 epochs on CPU
        │             -> models/nomic-pci-lora/adapter, merged/, training_log.json
        ▼
evaluate_retrieval.py recall@1, recall@3, MRR on unseen documents for MiniLM, base Nomic, + BM25,
                      fine-tuned, fine-tuned + BM25; and the agent's hit@3 on the hand-made samples
                      with fixed-size vs Docling chunks
                      -> results.md
```

**Test set:** 6 generated documents the model never trained on, plus the hand-made samples. It is split by document, like a new client's evidence. Test queries are the agent's exact catalog queries; paraphrases are used only in training.

**Using the fine-tuned model in the agent:** set `EMBED_BACKEND=st-lora` in `.env`, run `scripts\ingest_standard.py` (re-embeds the cached standard chunks into the PGVector collection `standard_st-lora`), then `scripts\run_samples.py`, and compare `reports\run_samples_st-lora.json` with the frozen `reports\stage1_baseline.json`. Remove the line to go back to base Nomic; stage 1's files are never overwritten.

**Which model is the default: base Nomic** (decided 2026-12-07). The full agent run with the fine-tuned model got verdicts 98% (64/65) and retrieval 100%; base Nomic + BM25 already gets 100% and 100% on the same samples, so there was nothing left to gain there. The fine-tuned model also needs torch and sentence-transformers wherever it embeds, which base Nomic through fastembed doesn't. Switch when the evidence gets harder than the samples (real client documents, a larger test set), where the unseen-document numbers say it should help (answering passage first: 77% for base + BM25, 96% for fine-tuned + BM25, in [results.md](results.md)). The [hard sample set](../README.md#the-hard-sample-set-evidence-that-looks-like-what-clients-send) is that test. It is written by a different author from the Gemini documents the model trained on, so it also shows whether the model learned PCI meaning or Gemini's style. First result (2026-12-08, retrieval only, 96 checks): vector search alone improves (MMR 90% → 96%), so the model does carry over to a new writer. With hybrid search, the agent's default, the gain is one check (94% → 95%), so base Nomic stays the default. Details: the main [README](../README.md#stage-2-fine-tuning-the-embedding-model).

## Run

From the project folder, after installing `requirements.txt` and `requirements-finetune.txt`:

```powershell
.venv\Scripts\python -m finetune.generate_corpus
.venv\Scripts\python -m finetune.build_golden
.venv\Scripts\python -m finetune.train_lora
.venv\Scripts\python -m finetune.evaluate_retrieval
```

**Training takes hours on a CPU** (338 steps, about a minute each), so `train_lora` saves a checkpoint every 10 steps in `models/nomic-pci-lora/checkpoints/` (the last two are kept, about 15 MB each). If it stops, run the same command again: it resumes from the newest complete checkpoint, with the optimizer, learning-rate schedule and data order where they were. `--fresh` starts over; `--max-steps 2 --save-steps 1` is a quick smoke test in a separate folder. To run it in its own window with a log (`models/nomic-pci-lora/train.log`), so closing the editor doesn't stop it:

```powershell
Start-Process powershell -ArgumentList '-NoExit','-ExecutionPolicy','Bypass','-File','finetune\run_training.ps1'
```

**Faster: train on a free Kaggle GPU** (about 3 minutes of training on a T4). `train_lora` uses a GPU with mixed precision when there is one. Import [kaggle_train.ipynb](kaggle_train.ipynb) into Kaggle (*Create → New notebook → File → Import notebook*), set *Accelerator* to a GPU and turn *Internet* on, then *Run all*. It clones this repository (the golden data is in it), installs the pinned versions, trains, and leaves `nomic-pci-lora.zip` (~485 MB: the adapter, the merged model and the training log) with a download link. Unzip it into `models/` here and run `evaluate_retrieval`.

`.env` needs `GOOGLE_API_KEY`. Every Gemini response is cached in `golden/cache/`, so reruns are free and repeatable. Delete a cache file to regenerate that one item.

## Notes

- **Gemini quota:** the free tier allows 20 requests per model per day. `gemini.py` switches to the next model when one runs out (gemini-2.5-flash, 3.5-flash, 3.5-flash-lite, …), and each cached response records which model wrote it. A full build from scratch is about 70 requests. When this was built, gemini-3.8-flash was overloaded (one call took 14 minutes), so 2.5-flash is the default.
- **Versions:** `transformers` is held below 5 because Nomic's own model code (`trust_remote_code`) breaks on 5.x, and `huggingface-hub` below 1 to match. Docling works with both, so stage 1 is unaffected.
- **Confidentiality:** only synthetic documents and public PCI DSS concepts are sent to Gemini. With real client evidence you would label with a self-hosted model, or use the assessor feedback, which this pipeline already reads.
- **What fine-tuning can't fix:** wrong judgements on the right passage (that's what assessor corrections are for), bad text extraction, and unclear prechecks. The 👎 *cause* field in the app tells these apart.
- **Scale:** this is a small synthetic set (≈2,900 triplets), trained in 3 minutes on a free GPU (or hours on a CPU). The aim is a measured, honest before/after, not a production model.
