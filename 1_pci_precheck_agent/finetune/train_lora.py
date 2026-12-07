"""Step 3: LoRA fine-tune of the Nomic embedding model on the golden triplets.

- LoRA adapters on the attention layers (Wqkv, out_proj): about 1% of the weights are trained,
  so it runs on a CPU and can't drift far from the base model.
- MultipleNegativesRankingLoss: for each query, its positive must score higher than its hard negative
  and than every other passage in the batch. NO_DUPLICATES batches keep a passage from appearing twice
  in one batch (it would count as a negative for its own query).
- Nomic's prefixes are kept: "search_query: " on queries, "search_document: " on passages.

Saves models/nomic-pci-lora/adapter (LoRA weights only), merged/ (ready to use) and training_log.json.
Run from the project folder:  .venv\\Scripts\\python -m finetune.train_lora
"""

import json
import random
import time

from datasets import Dataset
from peft import LoraConfig, get_peft_model
from sentence_transformers import (SentenceTransformer, SentenceTransformerTrainer,
                                   SentenceTransformerTrainingArguments, losses)
from sentence_transformers.sentence_transformer.training_args import BatchSamplers

from config import EMBED_MODEL, GOLDEN_DIR, LORA_DIR, MAX_CHUNK_TOKENS

EPOCHS = 2
BATCH_SIZE = 16
LEARNING_RATE = 2e-4  # LoRA trains few weights, so a higher rate than full fine-tuning
EVAL_SHARE = 0.1  # documents held out for the validation loss


def load_triplets() -> tuple[Dataset, Dataset]:
    rows = [json.loads(line) for line in (GOLDEN_DIR / "train.jsonl").read_text(encoding="utf-8").splitlines()]
    doc_ids = sorted({r["doc_id"] for r in rows})
    eval_docs = set(random.Random(42).sample(doc_ids, max(1, int(len(doc_ids) * EVAL_SHARE))))

    def to_dataset(subset: list[dict]) -> Dataset:
        return Dataset.from_dict({
            "anchor": ["search_query: " + r["query"] for r in subset],
            "positive": ["search_document: " + r["positive"] for r in subset],
            "negative": ["search_document: " + r["negative"] for r in subset],
        })

    train = [r for r in rows if r["doc_id"] not in eval_docs]
    held_out = [r for r in rows if r["doc_id"] in eval_docs]
    print(f"{len(train)} training triplets, {len(held_out)} validation triplets ({len(eval_docs)} documents)")
    return to_dataset(train), to_dataset(held_out)


def main() -> None:
    train, validation = load_triplets()

    model = SentenceTransformer(EMBED_MODEL, trust_remote_code=True)
    model.max_seq_length = MAX_CHUNK_TOKENS + 32  # chunks are <= MAX_CHUNK_TOKENS, plus the prefix
    lora = LoraConfig(r=16, lora_alpha=32, lora_dropout=0.1, target_modules=["Wqkv", "out_proj"])
    model[0].model = get_peft_model(model[0].model, lora)  # auto_model is a read-only alias of .model
    model[0].model.print_trainable_parameters()

    args = SentenceTransformerTrainingArguments(
        output_dir=str(LORA_DIR / "checkpoints"),
        num_train_epochs=EPOCHS,
        per_device_train_batch_size=BATCH_SIZE,
        per_device_eval_batch_size=BATCH_SIZE,
        learning_rate=LEARNING_RATE,
        warmup_ratio=0.1,
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        eval_strategy="epoch",
        save_strategy="no",
        logging_steps=10,
        report_to="none",
        use_cpu=True,
        seed=42,
    )
    trainer = SentenceTransformerTrainer(model=model, args=args, train_dataset=train, eval_dataset=validation,
                                         loss=losses.MultipleNegativesRankingLoss(model))
    start = time.time()
    trainer.train()
    minutes = (time.time() - start) / 60

    LORA_DIR.mkdir(parents=True, exist_ok=True)
    model[0].model.save_pretrained(str(LORA_DIR / "adapter"))
    model[0].model = model[0].model.merge_and_unload()  # plain Nomic weights with LoRA folded in
    model.save(str(LORA_DIR / "merged"))

    log = [{k: v for k, v in e.items() if k in ("epoch", "step", "loss", "eval_loss")} for e in trainer.state.log_history]
    (LORA_DIR / "training_log.json").write_text(json.dumps({"minutes": round(minutes, 1), "log": log}, indent=1))
    losses_seen = [e["loss"] for e in log if "loss" in e]
    evals = [e["eval_loss"] for e in log if "eval_loss" in e]
    print(f"\nTrained in {minutes:.1f} min. Training loss {losses_seen[0]:.3f} -> {losses_seen[-1]:.3f}; "
          f"validation loss by epoch: {[round(e, 3) for e in evals]}")
    print(f"Saved {LORA_DIR / 'adapter'} and {LORA_DIR / 'merged'}")


if __name__ == "__main__":
    main()
