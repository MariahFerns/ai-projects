"""The evaluation's own checks (eval/metrics.py) and its fixture: no LLM, browser or network needed."""
import json
from pathlib import Path

from eval.metrics import STORIES, ac_count, ac_ids_in, case_mix, count_tests, parse_judge

FIXTURE = Path(__file__).resolve().parent.parent / "eval" / "fixture"


def test_ac_count():
    assert ac_count("1. First\n2. Second\n3. Third") == 3
    assert ac_count("No numbered criteria here") == 0


def test_ac_ids_in_lists_and_ranges():
    assert ac_ids_in("AC-1, AC-3") == {1, 3}
    assert ac_ids_in("covers AC2 and ac 4") == {2, 4}
    assert ac_ids_in("AC-1 to AC-3") == {1, 2, 3}
    assert ac_ids_in("AC-2-4") == {2, 3, 4}
    assert ac_ids_in("risk: state persistence") == set()
    assert ac_ids_in("| **AC\u20111** | ... | **AC\u20112** |") == {1, 2}  # non-breaking hyphens, as gpt-oss writes them


def test_case_mix():
    cases = [{"type": "positive"}, {"type": "negative"}, {"type": "negative"}, {"type": "edge"}]
    assert case_mix(cases) == {"positive": 1, "negative": 2, "edge": 1}


def test_count_tests_reads_junit(tmp_path):
    xml = tmp_path / "junit.xml"
    xml.write_text('<testsuites><testsuite tests="5" failures="1" errors="1" skipped="1"/></testsuites>')
    assert count_tests(xml) == {"tests": 5, "passed": 2, "failed": 1, "errors": 1, "skipped": 1}
    assert count_tests(tmp_path / "missing.xml")["tests"] == 0


def test_parse_judge_handles_thinking_and_code_fences():
    answer = '<think>hmm</think>\n```json\n{"AC-1": {"covered": true, "by": ["TC-001"]}, "AC-2": {"covered": false}}\n```'
    assert parse_judge(answer, 3) == {1: True, 2: False, 3: False}


def test_fixture_stories_and_planted_bugs():
    for key, bug in STORIES.items():
        story = json.loads((FIXTURE / "stories" / f"{key}.json").read_text(encoding="utf-8"))
        assert ac_count(story["acceptance_criteria"]) >= 4
        buggy = list((FIXTURE / "mutants" / bug).iterdir())
        assert len(buggy) == 1 and (FIXTURE / "shop_app" / buggy[0].name).exists()
        assert buggy[0].read_text(encoding="utf-8") != (FIXTURE / "shop_app" / buggy[0].name).read_text(encoding="utf-8")


def test_nothing_the_agents_read_mentions_the_planted_bugs():
    for folder in ("shop_app", "architecture", "wiki", "automation_repo", "stories"):
        for f in (FIXTURE / folder).rglob("*"):
            if f.is_file():
                text = f.read_text(encoding="utf-8").lower()
                assert "mutant" not in text and "planted" not in text, f
