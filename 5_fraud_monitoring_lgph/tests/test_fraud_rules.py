"""Tests for the fraud scoring rules (fraud_rules.py). No Streamlit, LLM or network needed."""
import csv
from pathlib import Path

import pytest

from fraud_rules import compute_fraud_score, get_risk, parse_amount, signals

NEW_USER, ONE_TXN, FREQUENT = [], [{}], [{}, {}]


@pytest.mark.parametrize("text, amount", [
    ("Payment of 2500 INR to Amazon India", 2500.0),
    ("Transfer of 120000 INR via offshore wire", 120000.0),
    ("no number here", 0),
    ("3 items for 999 INR", 999.0),                # the number next to INR, not the first one
    ("Payment of 2,40,000 INR to a vendor", 240000.0),  # Indian grouping
    ("Paid Rs. 1,250.50 at a pharmacy", 1250.0),
    ("Order 12 for ₹4,500", 4500.0),
    ("Order 12, no currency", 12.0),               # no currency: the first number
])
def test_parse_amount(text, amount):
    assert parse_amount(text) == amount


@pytest.mark.parametrize("amount, points", [(50000, 0), (50001, 30), (100000, 30), (100001, 30), (10, 45), (11, 0)])
def test_amount_bands(amount, points):
    assert compute_fraud_score("card payment", amount, ONE_TXN) == points


def test_large_amount_counts_more_with_another_signal():
    assert compute_fraud_score("car down payment", 250000, ONE_TXN) == 30        # alone: LOW
    assert compute_fraud_score("wire to an unknown account", 250000, ONE_TXN) == 90  # 50 + 40: HIGH


@pytest.mark.parametrize("text", ["offshore transfer", "UNKNOWN merchant", "crypto exchange", "USDT from a P2P seller"])
def test_risky_words_add_40(text):
    assert compute_fraud_score(text, 500, ONE_TXN) == 40


@pytest.mark.parametrize("text, points", [
    ("call from someone claiming to be bank staff", 45),
    ("lottery prize fee via a collect request", 90),   # scam cues count up to two
    ("payment from a new device at 2 AM", 50),         # takeover 35 + odd hour 15
    ("IMPS to a new beneficiary", 35),
    ("groceries at DMart", 0),
])
def test_signal_groups(text, points):
    assert compute_fraud_score(text, 500, ONE_TXN) == points


def test_signals_name_their_points():
    assert signals("Wire to an unknown account", 120000) == [("large amount (over 1 lakh)", 50),
                                                              ("risky or unknown destination", 40)]


def test_history_points():
    assert compute_fraud_score("card payment", 500, NEW_USER) == 20
    assert compute_fraud_score("card payment", 500, ONE_TXN) == 0
    assert compute_fraud_score("card payment", 500, FREQUENT) == 5


def test_score_is_capped_at_100():
    assert compute_fraud_score("offshore wire", 200000, NEW_USER) == 100  # 50 + 40 + 20


@pytest.mark.parametrize("score, risk", [(0, "LOW"), (39, "LOW"), (40, "MEDIUM"), (80, "MEDIUM"), (81, "HIGH"), (100, "HIGH")])
def test_risk_thresholds(score, risk):
    assert get_risk(score) == risk


def score_row(description, history=NEW_USER):
    return get_risk(compute_fraud_score(description, parse_amount(description), history))


def test_sample_csv_rows_get_expected_risk():
    path = Path(__file__).resolve().parents[1] / "sample_fraud_transactions.csv"
    rows = {r["txn_id"]: r for r in csv.DictReader(path.open(encoding="utf-8"))}
    assert len(rows) == 20
    assert all(score_row(r["description"]) in {"LOW", "MEDIUM", "HIGH"} for r in rows.values())
    assert score_row(rows["TXN-A01"]["description"]) == "LOW"      # 2,500 INR to Amazon India: new user only (20)
    assert score_row(rows["TXN-A02"]["description"]) == "HIGH"     # 120,000 INR offshore wire: 50 + 40 + 20
    assert score_row(rows["TXN-A03"]["description"]) == "MEDIUM"   # 65,000 INR laptop: 30 + 20
