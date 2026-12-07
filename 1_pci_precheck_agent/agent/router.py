"""The assistant's intent router: which specialist should answer a request?

Two stages, cheapest first:
    1. A TRAINED classifier: the request is embedded with the Nomic model the project already uses, and a
       logistic regression (scikit-learn) trained on data/router_examples.yaml picks the intent. It runs
       locally in a few milliseconds, costs nothing, gives the same answer every time, and its accuracy is
       measured on held-out examples (scripts/train_router.py).
    2. The LLM, only when the classifier isn't sure (top probability below ROUTER_MIN_CONFIDENCE) or hasn't
       been trained yet: structured output with the same intents and a one-line description of each.
Why not the LLM every time: every request would pay an LLM call and its latency just to pick a path, and its
choice can vary run to run. Why not the classifier alone: a request worded unlike any example deserves a
smarter look. Which stage decided is recorded (Prometheus assistant_routes_total, the supervisor's state).
"""

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field

from config import BASE_DIR

ROUTER_FILE = BASE_DIR / "models" / "router.joblib"
EXAMPLES_FILE = BASE_DIR / "data" / "router_examples.yaml"
ROUTER_MIN_CONFIDENCE = 0.6

INTENTS = {
    "review": "a question about ONE review: its documents, verdicts or reasons",
    "standard": "what PCI DSS requires, or how requirements and prechecks relate",
    "analytics": "counts, shares or trends across many reviews",
    "remediation": "how a client fixes a gap in their evidence",
    "readiness": "a readiness brief for one client before their next assessment",
    "jira_ticket": "create the Jira ticket for an approved thumbs-down fix",
    "out_of_scope": "anything else",
}
Intent = Literal["review", "standard", "analytics", "remediation", "readiness", "jira_ticket", "out_of_scope"]


def embed(texts: list[str]):
    """Requests as vectors, with the project's Nomic model (embedded as queries: "search_query: ...")."""
    import numpy as np

    from components.embeddings import NomicEmbeddings

    model = NomicEmbeddings()
    return np.array([model.embed_query(t) for t in texts])


@lru_cache(maxsize=1)
def _trained():
    """The saved classifier ({"model", "intents", "accuracy", ...}) or None if it hasn't been trained."""
    if not ROUTER_FILE.exists():
        return None
    import joblib

    return joblib.load(ROUTER_FILE)


def classify(question: str) -> tuple[str, float] | None:
    """(intent, probability) from the trained classifier, or None without one."""
    saved = _trained()
    if saved is None:
        return None
    probabilities = saved["model"].predict_proba(embed([question]))[0]
    best = int(probabilities.argmax())
    return str(saved["model"].classes_[best]), float(probabilities[best])


class IntentChoice(BaseModel):
    intent: Intent = Field(description="; ".join(f"{k}: {v}" for k, v in INTENTS.items()))


def route(question: str) -> dict:
    """{"intent", "confidence", "router": "trained" | "llm"}: the trained classifier if it's sure, else the LLM."""
    found = classify(question)
    if found and found[1] >= ROUTER_MIN_CONFIDENCE:
        return {"intent": found[0], "confidence": round(found[1], 3), "router": "trained"}
    from agent.llm import ask_structured

    choice = ask_structured(IntentChoice, "Which specialist of a PCI DSS evidence precheck team's assistant should "
                                          f"handle this request?\n\nRequest: {question}")
    return {"intent": choice.intent, "confidence": round(found[1], 3) if found else None, "router": "llm",
            "trained_guess": found[0] if found else None}
