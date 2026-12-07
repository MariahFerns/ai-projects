"""Tests for the fraud scoring rules (fraud_rules.py). No Streamlit, LLM or network needed."""
import csv
from pathlib import Path

import pytest

from fraud_rules import compute_fraud_score, get_risk, parse_amount

NEW_USER, ONE_TXN, FREQUENT = [], [{}], [{}, {}]


@pytest.mark.parametrize("text, amount", [
    ("Payment of 2500 INR to Amazon India", 2500.0),
    ("Transfer of 120000 INR via offshore wire", 120000.0),
    ("no number here", 0),
    ("3 items for 999 INR", 3.0),  # the first number wins
])
def test_parse_amount(text, amount):
    assert parse_amount(text) == amount


@pytest.mark.parametrize("amount, points", [(50000, 0), (50001, 30), (100000, 30), (100001, 50)])
def test_amount_bands(amount, points):
    assert compute_fraud_score("card payment", amount, ONE_TXN) == points


@pytest.mark.parametrize("text", ["offshore transfer", "UNKNOWN merchant", "cryto exchange"])
def test_risky_words_add_40(text):
    assert compute_fraud_score(text, 10, ONE_TXN) == 40


def test_history_points():
    assert compute_fraud_score("card payment", 10, NEW_USER) == 20
    assert compute_fraud_score("card payment", 10, ONE_TXN) == 0
    assert compute_fraud_score("card payment", 10, FREQUENT) == 5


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
