from pathlib import Path

import pytest

from ingestion.chunker import chunk_markdown
from ingestion.code_loader import chunk_code_repo
from ingestion.wiki_loader import wikitext_to_markdown
from tools.git_client import safe_path
from tools.runner import parse_jenkins_report, parse_junit


def test_chunk_markdown_keeps_heading_with_body_and_splits_large_sections():
    md = "intro text\n\n# Title\nbody one\n\n## Section\n" + ("para\n\n" * 2000)
    chunks = chunk_markdown(md, "doc.md", max_chars=500)
    assert chunks[0]["text"] == "intro text"
    assert chunks[1]["text"] == "Title\nbody one"
    assert all(len(c["text"]) <= 500 + len("Section\n") for c in chunks)
    assert len({c["id"] for c in chunks}) == len(chunks)


def test_code_loader_splits_python_by_definition(tmp_path: Path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "svc.py").write_text("import os\n\nX = 1\n\ndef a():\n    return 1\n\nclass B:\n    pass\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "skip.js").write_text("x")
    chunks = chunk_code_repo(tmp_path)
    sections = [c["section"] for c in chunks]
    assert sections == ["module", "def a", "class B"]
    assert all(c["source"] == "pkg/svc.py" for c in chunks)


def test_wikitext_conversion():
    md = wikitext_to_markdown("== Overview ==\nSee [[Payments|payment service]] '''now'''{{cite}}")
    assert md == "# Overview\nSee payment service **now**"


@pytest.mark.parametrize("bad", ["../evil.py", "/etc/x.py", "C:/x.py", "a/../../b.py"])
def test_safe_path_rejects_escapes(tmp_path, bad):
    with pytest.raises(ValueError):
        safe_path(tmp_path, bad)


def test_safe_path_accepts_relative(tmp_path):
    assert safe_path(tmp_path, "tests/checkout/test_a.py") == tmp_path / "tests" / "checkout" / "test_a.py"


def test_parse_junit(tmp_path: Path):
    xml = tmp_path / "j.xml"
    xml.write_text(
        '<testsuites><testsuite>'
        '<testcase classname="tests.test_c" name="test_tc_001_valid" time="1.5"/>'
        '<testcase classname="tests.test_c" name="test_tc_2_expired" time="2">'
        '<failure message="AssertionError">trace</failure></testcase>'
        '<testcase classname="tests.test_c" name="test_other"><skipped/></testcase>'
        '</testsuite></testsuites>')
    r = parse_junit(xml)
    assert (r["total"], r["passed"], r["failed"], r["skipped"]) == (3, 1, 1, 1)
    assert [c["tc_id"] for c in r["cases"]] == ["TC-001", "TC-002", ""]
    assert "trace" in r["cases"][1]["message"]


def test_parse_jenkins_report():
    r = parse_jenkins_report({"suites": [{"cases": [
        {"className": "t", "name": "test_tc_003", "status": "REGRESSION", "duration": 1, "errorDetails": "boom"},
        {"className": "t", "name": "test_b", "status": "FIXED", "duration": 1}]}]})
    assert (r["failed"], r["passed"]) == (1, 1)
    assert r["cases"][0]["tc_id"] == "TC-003"


def test_save_output_creates_sub_folders(tmp_path, monkeypatch):
    import config
    from agents.common import save_output

    monkeypatch.setattr(config, "OUTPUTS_DIR", tmp_path)
    path = save_output("DEMO-1", "scripts/tests__test_login.py", "def test_x(): pass\n")
    assert (tmp_path / "DEMO-1" / "scripts" / "tests__test_login.py").read_text(encoding="utf-8").startswith("def test_x")
    assert path.endswith("tests__test_login.py")
