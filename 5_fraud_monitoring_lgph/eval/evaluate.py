"""Evaluate the fraud rules (and, with --llm, the Explain button) on a labelled set of transactions.

    python eval/evaluate.py          # rules only: no key, no network (this also runs in CI)
    python eval/evaluate.py --llm    # also asks the LLM to explain 12 transactions (needs GROQ_API_KEY in .env)

The set (eval/labelled_transactions.csv) has 60 made-up transactions: 36 genuine and 24 fraud, labelled by the
fraud pattern each was written to show, before the rules were run on it. It includes patterns the rules were
not written for (card testing, account takeover, social engineering), because those are what a real stream holds.
The transactions are replayed in order, as the dashboard streams them, so "history" means the same as in the app.

The rules were then changed using what this set showed. So a second set (eval/holdout_transactions.csv: 40
transactions, 16 fraud, different wording, including genuine ones that look risky) was written before the change
and is scored separately: it is the fairer number for the current rules.

Results go to eval/results.json (the summary in the README comes from it).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fraud_rules import compute_fraud_score, explain_prompt, get_risk, parse_amount  # noqa: E402

DATA = HERE / "labelled_transactions.csv"
HOLDOUT = HERE / "holdout_transactions.csv"
RESULTS = HERE / "results.json"
LLM_MODEL = "openai/gpt-oss-120b"  # the model app3.py uses


def load(path: Path = DATA) -> list[dict]:
    with path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["true_amount"] = float(r["true_amount"])
        r["is_fraud"] = r["is_fraud"] == "1"
    return rows


def replay(rows: list[dict]) -> list[dict]:
    """Score each transaction the way app3.py's node_process does: history = every transaction before it."""
    history: list[dict] = []
    out = []
    for r in rows:
        amount = parse_amount(r["description"])
        score = compute_fraud_score(r["description"], amount, history)
        risk = get_risk(score)
        out.append({**r, "amount": amount, "score": score, "risk": risk})
        history.append({"text": r["description"], "amount": amount, "score": score, "risk": risk})
    return out


def confusion(scored: list[dict], flagged) -> dict:
    """Precision, recall etc. for 'flagged' (a predicate on a scored row) against the fraud label."""
    tp = sum(1 for r in scored if flagged(r) and r["is_fraud"])
    fp = sum(1 for r in scored if flagged(r) and not r["is_fraud"])
    fn = sum(1 for r in scored if not flagged(r) and r["is_fraud"])
    tn = sum(1 for r in scored if not flagged(r) and not r["is_fraud"])
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "precision": round(precision, 3), "recall": round(recall, 3), "f1": round(f1, 3),
        "false_positive_rate": round(fp / (fp + tn), 3) if fp + tn else 0.0,
    }


def rule_metrics(scored: list[dict]) -> dict:
    fraud = [r for r in scored if r["is_fraud"]]
    by_scenario: dict[str, dict] = defaultdict(lambda: {"n": 0, "high": 0, "medium_or_high": 0})
    for r in scored:
        s = by_scenario[r["scenario"]]
        s["n"] += 1
        s["high"] += r["risk"] == "HIGH"
        s["medium_or_high"] += r["risk"] in ("HIGH", "MEDIUM")
    fraud_value = sum(r["true_amount"] for r in fraud)
    return {
        "transactions": len(scored),
        "fraud": len(fraud),
        "genuine": len(scored) - len(fraud),
        "amount_parsed_correctly": round(sum(r["amount"] == r["true_amount"] for r in scored) / len(scored), 3),
        "risk_counts": {k: sum(r["risk"] == k for r in scored) for k in ("LOW", "MEDIUM", "HIGH")},
        # HIGH is what the app escalates to a person
        "escalated_high": confusion(scored, lambda r: r["risk"] == "HIGH"),
        # MEDIUM or HIGH: everything the dashboard colours as a concern
        "flagged_medium_or_high": confusion(scored, lambda r: r["risk"] in ("HIGH", "MEDIUM")),
        "fraud_value_escalated": round(
            sum(r["true_amount"] for r in fraud if r["risk"] == "HIGH") / fraud_value, 3) if fraud_value else 0.0,
        "by_scenario": dict(sorted(by_scenario.items())),
        "missed_fraud": [
            {"txn_id": r["txn_id"], "scenario": r["scenario"], "risk": r["risk"], "score": r["score"]}
            for r in fraud if r["risk"] != "HIGH"
        ],
        "false_alarms": [
            {"txn_id": r["txn_id"], "scenario": r["scenario"], "risk": r["risk"], "score": r["score"]}
            for r in scored if not r["is_fraud"] and r["risk"] == "HIGH"
        ],
        "flagged_genuine": [
            {"txn_id": r["txn_id"], "scenario": r["scenario"], "risk": r["risk"], "score": r["score"]}
            for r in scored if not r["is_fraud"] and r["risk"] != "LOW"
        ],
    }


# ---------------------------------------------------------------- Explain button (LLM)

# What the recommended action must say for each risk level (the prompt's own instructions)
SAFE_WORDS = ("safe", "approve", "no action", "no further")
REVIEW_WORDS = ("review", "verif", "monitor", "confirm", "check", "investigat", "contact")
SECTIONS = ("summary", "key signal", "recommended action")
NEGATION = re.compile(r"\b(no|not|without|nor|never)\b[^.;\n]{0,40}$|n't[^.;\n]{0,40}$")


def recommends_escalation(text: str) -> bool:
    """True if 'escalate' appears without a negation just before it ("no escalation required" doesn't count)."""
    return any(not NEGATION.search(text[max(0, m.start() - 60):m.start()])
               for m in re.finditer(r"escalat", text))


def check_explanation(risk: str, text: str) -> dict:
    low = text.lower()
    action = low[low.rfind("recommended action"):] if "recommended action" in low else low
    if risk == "LOW":
        ok = any(w in action for w in SAFE_WORDS) and not recommends_escalation(action)
    elif risk == "MEDIUM":
        ok = any(w in action for w in REVIEW_WORDS) and "appears safe" not in action
    else:
        ok = recommends_escalation(action)
    return {"action_matches_risk": ok, "has_all_sections": all(s in low for s in SECTIONS)}


def summarise_llm(cases: list[dict], model: str = LLM_MODEL) -> dict:
    n = len(cases)
    return {
        "model": model,
        "explanations": n,
        "action_matches_risk": round(sum(c["action_matches_risk"] for c in cases) / n, 3),
        "has_all_sections": round(sum(c["has_all_sections"] for c in cases) / n, 3),
        "median_seconds": sorted(c["seconds"] for c in cases)[n // 2],
        "cases": cases,
    }


def pick_for_llm(scored: list[dict], per_risk: int = 4) -> list[dict]:
    picked = []
    for risk in ("LOW", "MEDIUM", "HIGH"):
        picked += [r for r in scored if r["risk"] == risk][:per_risk]
    return picked


def llm_metrics(scored: list[dict]) -> dict:
    from dotenv import load_dotenv
    from langchain_groq import ChatGroq

    load_dotenv(HERE.parent / ".env")
    if not os.getenv("GROQ_API_KEY"):
        raise SystemExit("GROQ_API_KEY is not set: put it in .env (see .env.example)")
    llm = ChatGroq(model_name=LLM_MODEL, groq_api_key=os.environ["GROQ_API_KEY"])

    cases = []
    for r in pick_for_llm(scored):
        prompt = explain_prompt(r["description"], r["risk"], r["score"], "(not used in this evaluation)")
        for attempt in range(5):  # Groq's free tier answers 429 when the per-minute token limit is hit
            try:
                started = time.time()
                text = llm.invoke(prompt).content
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 4:
                    raise
                print(f"  retrying {r['txn_id']} ({type(e).__name__})")
                time.sleep(15)
        cases.append({"txn_id": r["txn_id"], "risk": r["risk"], "seconds": round(time.time() - started, 1),
                      **check_explanation(r["risk"], text), "explanation": text})
        print(f"  {r['txn_id']} {r['risk']:<6} action ok={cases[-1]['action_matches_risk']}")
    return summarise_llm(cases)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--llm", action="store_true", help="also evaluate the Explain button (needs GROQ_API_KEY)")
    args = parser.parse_args()

    scored = replay(load())
    results = {"rules": rule_metrics(scored), "rules_holdout": rule_metrics(replay(load(HOLDOUT)))}
    previous = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}
    if args.llm:
        results["explain_llm"] = llm_metrics(scored)
    elif "explain_llm" in previous:
        # keep the last LLM run when only the rules are re-run, re-checked so a change to the checks applies
        kept = previous["explain_llm"]
        cases = [{**c, **check_explanation(c["risk"], c["explanation"])} for c in kept["cases"]]
        results["explain_llm"] = summarise_llm(cases, kept["model"])

    for key, title in (("rules", "labelled set"), ("rules_holdout", "held-out set")):
        m = results[key]
        h, f = m["escalated_high"], m["flagged_medium_or_high"]
        print(f"{title}: {m['transactions']} transactions ({m['fraud']} fraud, {m['genuine']} genuine)")
        print(f"  amount parsed correctly: {m['amount_parsed_correctly']:.0%}")
        print(f"  escalated (HIGH):        precision {h['precision']:.0%}  recall {h['recall']:.0%}  "
              f"false alarms {h['fp']}  missed {h['fn']}")
        print(f"  flagged (MEDIUM+HIGH):   precision {f['precision']:.0%}  recall {f['recall']:.0%}  "
              f"genuine flagged {f['fp']}")
        print(f"  fraud value escalated:   {m['fraud_value_escalated']:.0%}")
        for name, s in m["by_scenario"].items():
            print(f"    {name:<34} {s['high']}/{s['n']} HIGH, {s['medium_or_high']}/{s['n']} MEDIUM or HIGH")
    if "explain_llm" in results:
        e = results["explain_llm"]
        print(f"Explain ({e['model']}): action matches risk {e['action_matches_risk']:.0%}, "
              f"all sections {e['has_all_sections']:.0%}, median {e['median_seconds']} s")

    RESULTS.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
