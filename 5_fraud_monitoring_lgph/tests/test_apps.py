"""Checks on the three Streamlit apps themselves. No LLM or network: the Explain answer is put in session state."""
import re
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from fraud_rules import next_step

ROOT = Path(__file__).resolve().parents[1]
APPS = ["app.py", "app2.py", "app3.py"]


def test_next_step():
    assert next_step("HIGH") == "hitl"
    assert next_step("MEDIUM") == next_step("LOW") == "end"


@pytest.mark.parametrize("app", APPS)
def test_route_names_match_the_edge_map(app):
    # app.py's route once returned "HITL" while its edge map said "hitl", so every HIGH-risk transaction crashed
    source = (ROOT / app).read_text(encoding="utf-8")
    edge_map = re.search(r"add_conditional_edges\(.*?\{(.*?)\}", source, re.S).group(1)
    assert set(re.findall(r'"(\w+)"\s*:', edge_map)) == {next_step("HIGH"), next_step("LOW")}
    assert 'return next_step(state["risk"])' in source


def test_saved_explanation_stays_after_a_rerun():
    # app.py has the lightest imports of the three; all three show the explanation the same way
    at = AppTest.from_file(str(ROOT / "app.py"))
    at.session_state["transactions"] = [{"id": 0, "text": "Card payment INR 500 at a grocery store",
                                         "amount": 500, "score": 0, "risk": "LOW"}]
    at.session_state["explanations"] = {0: "Saved explanation: the payment looks safe."}
    at.run(timeout=60)
    assert not at.exception
    assert [box.value for box in at.info] == ["Saved explanation: the payment looks safe."]
