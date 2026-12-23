"""The evaluation script itself: the labelled set loads, the metrics are computed right, the Explain checks work."""
from eval.evaluate import HOLDOUT, check_explanation, confusion, load, recommends_escalation, replay, rule_metrics


def test_labelled_set_is_well_formed():
    rows = load()
    assert len(rows) == 60
    assert len({r["txn_id"] for r in rows}) == 60
    assert sum(r["is_fraud"] for r in rows) == 24
    assert all(r["scenario"] for r in rows)


def test_holdout_set_is_well_formed_and_separate():
    rows = load(HOLDOUT)
    assert len(rows) == 40 and sum(r["is_fraud"] for r in rows) == 16
    assert not {r["description"] for r in rows} & {r["description"] for r in load()}


def test_replay_uses_every_earlier_transaction_as_history():
    rows = [
        {"description": "Payment of 100 INR", "is_fraud": False, "true_amount": 100.0},
        {"description": "Payment of 100 INR", "is_fraud": False, "true_amount": 100.0},
        {"description": "Payment of 100 INR", "is_fraud": False, "true_amount": 100.0},
    ]
    scores = [r["score"] for r in replay(rows)]
    assert scores == [20, 0, 5]  # new user, one earlier transaction, two or more earlier transactions


def test_confusion_counts_and_rates():
    scored = [
        {"is_fraud": True, "risk": "HIGH"},
        {"is_fraud": True, "risk": "LOW"},
        {"is_fraud": False, "risk": "HIGH"},
        {"is_fraud": False, "risk": "LOW"},
        {"is_fraud": False, "risk": "LOW"},
    ]
    m = confusion(scored, lambda r: r["risk"] == "HIGH")
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (1, 1, 1, 2)
    assert m["precision"] == 0.5 and m["recall"] == 0.5 and m["f1"] == 0.5
    assert m["false_positive_rate"] == round(1 / 3, 3)


def test_rule_metrics_on_the_labelled_set_are_consistent():
    m = rule_metrics(replay(load()))
    h = m["escalated_high"]
    assert h["tp"] + h["fn"] == m["fraud"]
    assert h["fp"] + h["tn"] == m["genuine"]
    assert sum(m["risk_counts"].values()) == m["transactions"]
    assert len(m["missed_fraud"]) == h["fn"]


def test_negated_escalation_is_not_a_recommendation():
    assert recommends_escalation("escalate to the fraud team")
    assert not recommends_escalation("no further investigation or escalation is required")
    assert not recommends_escalation("approve; does not need escalation")


def test_explanation_checks_per_risk_level():
    low_ok = "Summary: fine.\nKey Signals: none.\nRecommended action: approve, no escalation required."
    high_ok = "Summary: bad.\nKey Signals: offshore.\nRecommended action: block and escalate to fraud ops."
    assert check_explanation("LOW", low_ok) == {"action_matches_risk": True, "has_all_sections": True}
    assert check_explanation("HIGH", high_ok)["action_matches_risk"]
    assert not check_explanation("HIGH", low_ok)["action_matches_risk"]
    assert not check_explanation("LOW", high_ok)["action_matches_risk"]
    assert check_explanation("MEDIUM", "Recommended action: verify with the customer")["action_matches_risk"]
    assert check_explanation("MEDIUM", "Recommended action: hold and start a secondary verification")["action_matches_risk"]
    assert not check_explanation("LOW", "Recommended action: approve")["has_all_sections"]
