"""Fraud scoring rules shared by app.py, app2.py and app3.py.

Plain functions with no Streamlit, LLM or network, so they can be tested on their own (tests/test_fraud_rules.py).
"""
import re

# Words in the transaction text that add risk. ("cryto" is kept as it was written; see the README.)
RISKY_WORDS = ["cryto", "offshore", "unknown"]


def parse_amount(text):
    """The first number in the text, e.g. 'Payment of 2500 INR ...' -> 2500.0. No number -> 0."""
    match = re.search(r"\d+", text)
    return float(match.group()) if match else 0


def compute_fraud_score(text, amount, history):
    """0-100: points for a large amount, risky words, and the customer's transaction history."""
    score = 0

    # large amounts
    if amount > 100000:
        score += 50
    elif amount > 50000:
        score += 30

    # risky words
    if any(k in text.lower() for k in RISKY_WORDS):
        score += 40

    # new user (no history)
    if len(history) == 0:
        score += 20

    # frequent transactions
    if len(history) >= 2:
        score += 5

    return min(score, 100)


def get_risk(score):
    """HIGH above 80, MEDIUM from 40 to 80, LOW below 40."""
    if score > 80:
        return "HIGH"
    elif score >= 40:
        return "MEDIUM"
    else:
        return "LOW"


def explain_prompt(text, risk, score, context=""):
    """The prompt behind the dashboard's Explain button (app2.py, app3.py), also used by eval/evaluate.py --llm."""
    return f"""You are a fraud analyst.

Transaction:
{text}

Risk Level:
{risk}

Fraud Score:
{score}

Similar Transactions:
{context}

Instructions:
- If risk is LOW -> say transaction appears safe
- If risk is MEDIUM -> explain concerns
- If risk is HIGH -> explain fraud indicators and recommend escalation

Output:
- Summary in 2 lines
- Key Signals
- Recommended action (MUST align with risk level)
"""
