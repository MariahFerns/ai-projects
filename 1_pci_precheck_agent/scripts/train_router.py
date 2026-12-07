r"""Trains the assistant's intent router (agent/router.py) and measures it on held-out examples.

    .venv\Scripts\python scripts\train_router.py

1. Embeds every example in data/router_examples.yaml with the project's Nomic model.
2. Holds out 20% of each intent, trains a logistic regression on the rest, and reports accuracy on the held-out
   part: requests the classifier has never seen. Also how many would go to the LLM (confidence < 0.6), and
   the same numbers averaged over 5 folds (steadier than one split of a small set).
3. Retrains on all examples and saves models/router.joblib (with the measured accuracy).
No LLM calls. Rerun after adding examples.
"""

import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import joblib  # noqa: E402
import numpy as np  # noqa: E402
import yaml  # noqa: E402
from sklearn.linear_model import LogisticRegression  # noqa: E402
from sklearn.metrics import classification_report  # noqa: E402
from sklearn.model_selection import StratifiedKFold, train_test_split  # noqa: E402

from agent.router import EXAMPLES_FILE, ROUTER_FILE, ROUTER_MIN_CONFIDENCE, embed  # noqa: E402
from config import EMBED_BACKEND  # noqa: E402

# Regularisation strength, chosen by 5-fold cross-validation on these examples (measured):
#   C=10   89% right, but only 50% of requests sure enough to skip the LLM (99% right when sure)
#   C=100  89% right, 80% skip the LLM, 95% right when sure    <- the balance: 4 in 5 requests cost no LLM call
#   C=1000 90% right, 88% skip the LLM, 93% right when sure
C = 100


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    examples = yaml.safe_load(EXAMPLES_FILE.read_text(encoding="utf-8"))
    texts = [t for intent, items in examples.items() for t in items]
    labels = [intent for intent, items in examples.items() for _ in items]
    print(f"{len(texts)} examples: " + ", ".join(f"{k} {v}" for k, v in Counter(labels).items()))
    vectors = embed(texts)

    # Held-out test: stratified, so every intent is in both parts
    x_train, x_test, y_train, y_test = train_test_split(vectors, labels, test_size=0.2, stratify=labels, random_state=7)
    model = LogisticRegression(max_iter=5000, C=C)
    model.fit(x_train, y_train)
    probabilities = model.predict_proba(x_test)
    predicted = model.classes_[probabilities.argmax(axis=1)]
    accuracy = float((predicted == y_test).mean())
    confident = probabilities.max(axis=1) >= ROUTER_MIN_CONFIDENCE
    confident_accuracy = float((predicted[confident] == [y for y, c in zip(y_test, confident) if c]).mean()) if confident.any() else 0
    print(f"\nHeld-out accuracy: {accuracy:.0%} ({sum(predicted == y_test)}/{len(y_test)})")
    print(f"Sure enough to skip the LLM (>= {ROUTER_MIN_CONFIDENCE}): {confident.mean():.0%} of requests, "
          f"{confident_accuracy:.0%} of those right; the rest go to the LLM")
    print(classification_report(y_test, predicted, zero_division=0))
    y_all, right, sure, right_sure = np.array(labels), 0, 0, 0
    for train, test in StratifiedKFold(5, shuffle=True, random_state=7).split(vectors, y_all):
        fold = LogisticRegression(max_iter=5000, C=C).fit(vectors[train], y_all[train])
        p = fold.predict_proba(vectors[test])
        guess, conf = fold.classes_[p.argmax(axis=1)], p.max(axis=1) >= ROUTER_MIN_CONFIDENCE
        right += (guess == y_all[test]).sum()
        sure += conf.sum()
        right_sure += (guess[conf] == y_all[test][conf]).sum()
    cv = {"accuracy": float(right / len(labels)), "skips_llm": float(sure / len(labels)),
          "right_when_sure": float(right_sure / max(sure, 1))}
    print(f"5-fold cross-validation: {cv['accuracy']:.0%} right, {cv['skips_llm']:.0%} skip the LLM, "
          f"{cv['right_when_sure']:.0%} of those right")
    # The same split of the texts (same random_state), to list the requests the classifier got wrong
    test_texts = train_test_split(texts, labels, test_size=0.2, stratify=labels, random_state=7)[1]
    for text, y, p, conf in zip(test_texts, y_test, predicted, probabilities.max(axis=1)):
        if y != p:
            print(f"  missed: '{text}' -> {p} ({conf:.2f}), should be {y}")

    final = LogisticRegression(max_iter=5000, C=C).fit(vectors, labels)
    ROUTER_FILE.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump({"model": final, "intents": sorted(set(labels)), "embed_backend": EMBED_BACKEND,
                 "held_out_accuracy": accuracy, "cross_validation": cv, "C": C,
                 "examples": len(texts)}, ROUTER_FILE)
    print(f"\nSaved {ROUTER_FILE.relative_to(ROOT)} (trained on all {len(texts)} examples)")


if __name__ == "__main__":
    main()
