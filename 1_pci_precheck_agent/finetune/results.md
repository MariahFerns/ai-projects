# Retrieval results (2026-12-07 10:18)

## 1. Golden test set (84 queries on 13 unseen documents)

| Model | recall@1 | recall@3 | MRR | recall@3 generated docs | recall@3 hand-made samples |
|---|---|---|---|---|---|
| all-MiniLM-L6-v2 | 52% | 76% | 0.683 | 74% | 78% |
| Nomic base | 67% | 90% | 0.795 | 92% | 89% |
| Nomic base + BM25 | 77% | 98% | 0.871 | 97% | 98% |
| Nomic fine-tuned | 92% | 100% | 0.958 | 100% | 100% |
| Nomic fine-tuned + BM25 | 96% | 100% | 0.982 | 100% | 100% |

Overfitting check (catalog queries on 150 training-document queries):

| Model | recall@1 train | recall@1 test |
|---|---|---|
| Nomic base | 65% | 67% |
| Nomic fine-tuned | 98% | 92% |

## 2. The agent's task on the hand-made samples (hit@3: the proving phrase is in the top 3)

| Chunking | Model | hit@3 |
|---|---|---|
| fixed-size, 400 chars | Nomic base | 85% (47/55) |
| Docling | all-MiniLM-L6-v2 | 82% (45/55) |
| Docling | Nomic base | 93% (51/55) |
| Docling | Nomic fine-tuned | 100% (55/55) |
