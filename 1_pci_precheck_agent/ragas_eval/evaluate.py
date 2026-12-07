r"""RAGAS scores for the precheck agent (step 2 of 2; uses an LLM as the judge).

    .venv\Scripts\python scripts\ragas_dataset.py                               step 1: the dataset (no LLM)
    ragas_eval\.venv\Scripts\python ragas_eval\evaluate.py --dry-run            check the dataset loads (no LLM)
    ragas_eval\.venv\Scripts\python ragas_eval\evaluate.py --limit 10           score 10 samples (Groq)
    ragas_eval\.venv\Scripts\python ragas_eval\evaluate.py                      score all of them

What the three metrics add to our own evaluation (run_samples.py measures verdict agreement and whether the
right passage was retrieved, by a phrase match):
    faithfulness                  is every claim in the agent's REASON supported by the passages it was given?
                                  (a right verdict with an invented reason still scores low)
    context_recall                do the retrieved passages contain what the answer key needs? (a judged
                                  version of our phrase-match "retrieval hit")
    context_precision             are the passages that matter ranked first? (our hit rate only asks "in the top 3?")

Cost: about 2 judge calls per metric per sample (~400k tokens for all 45 samples and 3 metrics), more than
Groq's free daily limit for one model. --limit scores a subset; the judge model is RAGAS_JUDGE_MODEL (default
llama-3.3-70b-versatile: strong at the JSON RAGAS asks for, and a separate daily budget from the agent's model).
Writes reports/ragas_<backend>.json next to the dataset. Own venv (ragas_eval/requirements.txt): RAGAS's
dependencies would conflict with the agent's.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

PROJECT = Path(__file__).resolve().parents[1]
load_dotenv(PROJECT / ".env")


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="RAGAS scores for the precheck agent")
    parser.add_argument("--backend", default=os.getenv("EMBED_BACKEND", "fastembed"))
    parser.add_argument("--limit", type=int, help="score only the first N samples")
    parser.add_argument("--dry-run", action="store_true", help="load the dataset, no LLM calls")
    args = parser.parse_args()

    from ragas import EvaluationDataset, evaluate
    from ragas.llms import LangchainLLMWrapper
    # RAGAS 0.4 keeps these classic metric classes in private modules (pinned version: ragas_eval/requirements.txt)
    from ragas.metrics._context_precision import LLMContextPrecisionWithReference
    from ragas.metrics._context_recall import LLMContextRecall
    from ragas.metrics._faithfulness import Faithfulness
    from ragas.run_config import RunConfig

    source = PROJECT / "reports" / f"ragas_dataset_{args.backend}.json"
    if not source.exists():
        sys.exit(rf"No dataset: run  .venv\Scripts\python scripts\ragas_dataset.py  first ({source.name})")
    data = json.loads(source.read_text(encoding="utf-8"))
    samples = data["samples"][: args.limit] if args.limit else data["samples"]
    fields = ("user_input", "retrieved_contexts", "response", "reference")
    dataset = EvaluationDataset.from_list([{k: s[k] for k in fields} for s in samples])
    print(f"{len(samples)} samples from {source.name} (evaluation run {data['run_at']})")
    if args.dry_run:
        print("Dry run: the dataset loads; no LLM calls made.")
        return

    from langchain_groq import ChatGroq

    model = os.getenv("RAGAS_JUDGE_MODEL", "llama-3.3-70b-versatile")
    judge = LangchainLLMWrapper(ChatGroq(model=model, temperature=0, max_retries=6))
    started = time.time()
    result = evaluate(dataset, metrics=[Faithfulness(), LLMContextRecall(), LLMContextPrecisionWithReference()],
                      llm=judge, show_progress=True,
                      run_config=RunConfig(max_workers=2, max_retries=10, max_wait=60, timeout=240))
    frame = result.to_pandas()
    metrics = ["faithfulness", "context_recall", "llm_context_precision_with_reference"]
    rows = []
    for s, (_, r) in zip(samples, frame.iterrows()):
        rows.append({"sample": s["sample"], "precheck_id": s["precheck_id"], "verdict_ok": s["verdict_ok"],
                     "retrieval_hit": s["retrieval_hit"], **{m: (None if r[m] != r[m] else round(float(r[m]), 3)) for m in metrics}})

    def mean(metric, subset=rows):
        values = [r[metric] for r in subset if r[metric] is not None]
        return round(sum(values) / len(values), 3) if values else None

    summary = {m: mean(m) for m in metrics}
    # The useful comparison: does the judge agree with our own cheap checks?
    summary["faithfulness_when_verdict_right"] = mean("faithfulness", [r for r in rows if r["verdict_ok"]])
    summary["faithfulness_when_verdict_wrong"] = mean("faithfulness", [r for r in rows if not r["verdict_ok"]])
    summary["context_recall_when_hit"] = mean("context_recall", [r for r in rows if r["retrieval_hit"]])
    summary["context_recall_when_miss"] = mean("context_recall", [r for r in rows if not r["retrieval_hit"]])
    out = PROJECT / "reports" / f"ragas_{args.backend}.json"
    out.write_text(json.dumps({"judge": model, "samples_scored": len(rows), "seconds": round(time.time() - started),
                               "evaluation_run": data["run_at"], "summary": summary, "rows": rows}, indent=2),
                   encoding="utf-8")
    print(json.dumps(summary, indent=2))
    print(f"Saved {out.relative_to(PROJECT)}")


if __name__ == "__main__":
    main()
