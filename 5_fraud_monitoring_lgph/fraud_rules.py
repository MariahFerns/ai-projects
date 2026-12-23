"""Fraud scoring rules shared by app.py, app2.py and app3.py.

Plain functions with no Streamlit, LLM or network, so they can be tested on their own (tests/test_fraud_rules.py).
"""
import re

# Words in the transaction text that add risk: a risky or unknown destination
RISKY_WORDS = ["offshore", "unknown", "overseas", "shell company"]

# Signal groups added after the evaluation (eval/evaluate.py). Each group counts once, except scam cues (up to two).
CRYPTO_WORDS = ["crypto", "bitcoin", "usdt", "binance", "p2p"]
# Common scams in India: impersonation, lottery/KYC/customs fees, remote-access apps, task jobs, collect requests
SCAM_CUES = ["claiming to be", "lottery", "prize", "kyc", "customs", "remote access", "task-based", "task job",
             "job scheme", "guaranteed return", "double return", "digital arrest", "gift card", "investment tip",
             "telegram", "whatsapp", "by sms", "collect request"]
TAKEOVER_WORDS = ["new device", "unrecognised device", "unrecognized device", "new phone", "never used",
                  "password reset", "sim swap"]
ODD_HOURS = ["midnight", "1 am", "2 am", "3 am", "4 am"]
NEW_BENEFICIARY = ["new beneficiary", "newly added", "beneficiary added", "new payee"]
MICRO_CHARGE = 10  # INR: tiny charges are how stolen cards are tested


def parse_amount(text):
    """The transaction amount: the number written next to INR / Rs / ₹ (Indian grouping like '2,40,000' allowed),
    else the first number. 'Payment of 2500 INR ...' -> 2500.0. No number -> 0."""
    number = r"(\d{1,3}(?:,\d{2,3})+|\d+)(?:\.\d+)?"
    match = (re.search(number + r"\s*(?:INR|Rs\.?|rupees)", text, re.IGNORECASE)
             or re.search(r"(?:INR|Rs\.?|₹)\s*" + number, text, re.IGNORECASE)
             or re.search(number, text))
    return float(match.group(1).replace(",", "")) if match else 0


def signals(text, amount):
    """The risk signals in a transaction, with their points: [(name, points), ...]."""
    low = text.lower()

    def has(words):
        return any(w in low for w in words)

    found = []
    if 0 < amount <= MICRO_CHARGE:
        found.append(("micro charge (card testing)", 45))
    if has(RISKY_WORDS):
        found.append(("risky or unknown destination", 40))
    if has(CRYPTO_WORDS):
        found.append(("crypto", 40))
    cues = sum(c in low for c in SCAM_CUES)
    if cues:
        found.append(("scam cues", 45 * min(cues, 2)))
    if has(TAKEOVER_WORDS):
        found.append(("account takeover sign", 35))
    if has(ODD_HOURS):
        found.append(("odd hour", 15))
    if has(NEW_BENEFICIARY):
        found.append(("new beneficiary", 35))
    # A large amount raises the stakes of another signal; on its own (a car, school fees) it stays below MEDIUM
    if amount > 100000:
        found.insert(0, ("large amount (over 1 lakh)", 50 if found else 30))
    elif amount > 50000:
        found.insert(0, ("large amount (over 50,000)", 30))
    return found


def compute_fraud_score(text, amount, history):
    """0-100: points for each signal (amount, destination, crypto, scam cues, takeover, odd hour, new beneficiary)
    and the customer's transaction history."""
    score = sum(points for _, points in signals(text, amount))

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


def next_step(risk):
    """Where the graph goes after scoring: HIGH to a person ("hitl"), the rest to the end.
    The names are the keys of the apps' edge maps; app.py once returned "HITL" and crashed on HIGH risk."""
    return "hitl" if risk == "HIGH" else "end"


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
