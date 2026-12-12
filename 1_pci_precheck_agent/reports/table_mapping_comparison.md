# Table column mapping: model comparison

Written by `scripts/compare_table_mapping.py --report`. Every table of the sample files in `scripts/test_tables.py` (spreadsheets, OCR'd pictures, a Word table), mapped by the production call (`agent/nodes.map_table`), compared with the mapping from the header names, then each check's rule run with the model's mapping.

| | `openai/gpt-oss-120b` | `openai/gpt-oss-20b` |
|---|---|---|
| Date | 2026-12-11 | 2026-12-10 |
| Runs | 1 | 3 |
| Checks flagging exactly the answer key's rows | 29/29 | 87/87 |
| Header row right | 14/14 | 42/42 |
| Roles right / wrong / missed | 76 / 0 / 0 | 220 / 8 / 0 |
| Extra roles mapped | 0 | 0 |
| Same mapping every run | 15/15 | 11/15 |
| Tokens per call | 1331 | 1391 |
| Median time per call | 3849 ms | 16071 ms |
| Retries after a bad tool call | 0 | 2 |
| Calls that failed after retries | 0 | 0 |
| List price per 1,000 calls | $0.60 | no price |

## Checks whose flags differed from the answer key

None.
