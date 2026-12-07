"""Step 3: LoRA fine-tune of the Nomic embedding model on the golden triplets.

- LoRA adapters on the attention layers (Wqkv, out_proj): under 1% of the weights are trained,
  so it can run on a CPU (hours) and can't drift far from the base model. A GPU is used when present
  (finetune/kaggle_train.ipynb: a free Kaggle GPU, minutes).
- MultipleNegativesRankingLoss: for each query, its positive must score higher than its hard negative
  and than every other passage in the batch. NO_DUPLICATES batches keep a passage from appearing twice
  in one batch (it would count as a negative for its own query).
- Nomic's prefixes are kept: "search_query: " on queries, "search_document: " on passages.

Saves models/nomic-pci-lora/adapter (LoRA weights only), merged/ (ready to use) and training_log.json.

Checkpoints: every SAVE_STEPS steps into models/nomic-pci-lora/checkpoints/ (the last 2 are kept). A CPU run takes
hours, so if it stops (laptop closed, terminal shut), run the same command again: it resumes from the newest
complete checkpoint, with the optimizer, learning-rate schedule and data order where they were.

Run from the project folder:
    .venv\\Scripts\\python -m finetune.train_lora                 train, or resume if a checkpoint exists
    .venv\\Scripts\\python -m finetune.train_lora --fresh         ignore checkpoints, start again
    .venv\\Scripts\\python -m finetune.train_lora --max-steps 2 --save-steps 1
                                                                smoke test in checkpoints_smoke/ (no final model)
"""

import argparse
import json
import random
import time
from pathlib import Path

import torch
from datasets import Dataset
from peft import LoraConfig, get_peft_model, set_peft_model_state_dict
from safetensors.torch import load_file
from sentence_transformers import (SentenceTransformer, SentenceTransformerTrainer,
                                   SentenceTransformerTrainingArguments, losses)
from sentence_transformers.sentence_transformer.training_args import BatchSamplers
from transformers import TrainerCallback

from config import EMBED_MODEL, GOLDEN_DIR, LORA_DIR, MAX_CHUNK_TOKENS

EPOCHS = 2
BATCH_SIZE = 16
LEARNING_RATE = 2e-4  # LoRA trains few weights, so a higher rate than full fine-tuning
EVAL_SHARE = 0.1  # documents held out for the validation loss
SAVE_STEPS = 10  # about 10-15 minutes of CPU training between checkpoints
ADAPTER_IN_CHECKPOINT = "lora_adapter"  # the LoRA weights, in PEFT's format, inside each checkpoint


class SaveAdapter(TrainerCallback):
    """Writes the LoRA weights into each checkpoint in PEFT's own format, so resuming doesn't depend on how
    sentence-transformers saves a model whose transformer is wrapped by PEFT."""

    def __init__(self, model: SentenceTransformer):
        self.model = model

    def on_save(self, args, state, control, **kwargs):
        self.model[0].model.save_pretrained(str(Path(args.output_dir) / f"checkpoint-{state.global_step}"
                                                / ADAPTER_IN_CHECKPOINT))


class ResumableTrainer(SentenceTransformerTrainer):
    """On resume, loads the LoRA weights saved by SaveAdapter. The Trainer itself restores the optimizer,
    the learning-rate schedule, the step count and the random state, and skips the batches already seen."""

    def _load_from_checkpoint(self, resume_from_checkpoint, model=None):
        weights = load_file(str(Path(resume_from_checkpoint) / ADAPTER_IN_CHECKPOINT / "adapter_model.safetensors"))
        result = set_peft_model_state_dict(self.model[0].model, weights)
        if result.unexpected_keys:
            raise RuntimeError(f"Checkpoint doesn't match the model: {result.unexpected_keys[:3]}")


def last_complete_checkpoint(folder: Path) -> Path | None:
    """The newest checkpoint-N that has its LoRA weights (one cut off mid-save is skipped)."""
    done = [p for p in folder.glob("checkpoint-*")
            if (p / ADAPTER_IN_CHECKPOINT / "adapter_model.safetensors").exists() and (p / "trainer_state.json").exists()]
    return max(done, key=lambda p: int(p.name.split("-")[1]), default=None)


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
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true", help="ignore existing checkpoints")
    parser.add_argument("--max-steps", type=int, default=-1, help="stop after N steps (smoke test, no final model)")
    parser.add_argument("--save-steps", type=int, default=SAVE_STEPS)
    parser.add_argument("--no-fp16", action="store_true", help="on a GPU, train in full precision")
    opts = parser.parse_args()
    # A GPU is used when there is one (e.g. a Kaggle notebook: minutes instead of hours), with mixed precision
    gpu = torch.cuda.is_available()
    fp16 = gpu and not opts.no_fp16
    print(f"Device: {torch.cuda.get_device_name(0) + (' (fp16)' if fp16 else '') if gpu else 'CPU'}")
    smoke = opts.max_steps > 0
    checkpoints = LORA_DIR / ("checkpoints_smoke" if smoke else "checkpoints")
    resume = None if opts.fresh else last_complete_checkpoint(checkpoints)
    print(f"Resuming from {resume}" if resume else f"Starting fresh; checkpoints every {opts.save_steps} steps in {checkpoints}")

    train, validation = load_triplets()

    model = SentenceTransformer(EMBED_MODEL, trust_remote_code=True)
    model.max_seq_length = MAX_CHUNK_TOKENS + 32  # chunks are <= MAX_CHUNK_TOKENS, plus the prefix
    lora = LoraConfig(r=16, lora_alpha=32, lora_dropout=0.1, target_modules=["Wqkv", "out_proj"])
    model[0].model = get_peft_model(model[0].model, lora)  # auto_model is a read-only alias of .model
    model[0].model.print_trainable_parameters()

    args = SentenceTransformerTrainingArguments(
        output_dir=str(checkpoints),
        num_train_epochs=EPOCHS,
        max_steps=opts.max_steps,
        per_device_train_batch_size=BATCH_SIZE,
        per_device_eval_batch_size=BATCH_SIZE,
        learning_rate=LEARNING_RATE,
        warmup_ratio=0.1,
        batch_sampler=BatchSamplers.NO_DUPLICATES,
        eval_strategy="epoch",
        save_strategy="steps",
        save_steps=opts.save_steps,
        save_total_limit=2,
        logging_steps=10,
        report_to="none",
        use_cpu=not gpu,
        fp16=fp16,
        seed=42,
    )
    trainer = ResumableTrainer(model=model, args=args, train_dataset=train, eval_dataset=validation,
                               loss=losses.MultipleNegativesRankingLoss(model), callbacks=[SaveAdapter(model)])
    start = time.time()
    trainer.train(resume_from_checkpoint=str(resume) if resume else None)
    minutes = (time.time() - start) / 60
    if smoke:
        print(f"\nSmoke test done: {trainer.state.global_step} steps, checkpoints in {checkpoints}")
        return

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
