"""Offline tests: no Gemini call, no browser, no network.

The LLM is replaced by FakeLLM and Playwright by a fake browser, so the whole graph runs end to end in CI.
Each test works in its own temporary folder, because the app writes to a relative reports/ directory.
"""
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

import graph
from agents import website_analyzer
from report_generator import generate_report


class FakeLLM:
    """Answers every prompt with a fixed reply and remembers the prompts it got.

    The reply comes as a list of content parts, as langchain-google-genai 4.x returns it, so the agents must read
    `.text` (reading `.content` would pass a Python list on to the next step and into the report)."""

    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def invoke(self, prompt):
        self.prompts.append(prompt)
        return AIMessage(content=[{"type": "text", "text": self.reply, "extras": {}}])


class FakePage:
    def __init__(self, text, inputs, buttons):
        self.text, self.counts = text, {"input": inputs, "button": buttons}
        self.visited = None

    def goto(self, url, **kwargs):
        self.visited = url

    def screenshot(self, path, full_page):
        with open(path, "wb") as f:
            f.write(b"\x89PNG fake")

    def locator(self, selector):
        if selector == "body":
            return SimpleNamespace(inner_text=lambda: self.text)
        return SimpleNamespace(count=lambda: self.counts[selector])


def fake_playwright(page):
    """Stands in for sync_playwright(): `with sync_playwright() as p: p.chromium.launch(...).new_page(...)`."""
    browser = SimpleNamespace(new_page=lambda **kw: page, close=lambda: None)
    p = SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw: browser))

    class Ctx:
        def __enter__(self):
            return p

        def __exit__(self, *exc):
            return False

    return lambda: Ctx()


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def empty_state(url="https://example.test/login"):
    return {"url": url, "website_summary": "", "test_cases": "", "playwright_code": "", "report_path": "", "screenshot_path": ""}


def test_route_after_analyze():
    assert graph.route_after_analyze({"website_summary": "Simple static page"}) == "code"
    assert graph.route_after_analyze({"website_summary": "URL: https://example.test"}) == "testcases"


def test_analyze_website_summarises_the_page(monkeypatch):
    page = FakePage("Welcome " + "x" * 5000, inputs=2, buttons=1)
    monkeypatch.setattr(website_analyzer, "sync_playwright", fake_playwright(page))
    state = website_analyzer.analyze_website(empty_state())
    s = state["website_summary"]
    assert page.visited == "https://example.test/login"
    assert "Inputs found: 2" in s and "Buttons found: 1" in s
    assert "Welcome" in s and "x" * 2990 in s and "x" * 3000 not in s  # page text capped at 3,000 characters
    with open("reports/homepage.png", "rb") as f:
        assert f.read().startswith(b"\x89PNG")


def test_test_case_and_code_nodes_use_the_llm(monkeypatch):
    fake = FakeLLM("TC-1: log in with valid credentials")
    monkeypatch.setattr(graph, "llm", fake)
    state = graph.tc_node({**empty_state(), "website_summary": "URL: https://example.test/login"})
    assert state["test_cases"] == "TC-1: log in with valid credentials"
    assert "https://example.test/login" in fake.prompts[0]

    fake.reply = "test('login', async ({ page }) => {});"
    state = graph.code_node(state)
    assert state["playwright_code"].startswith("test('login'")
    assert "TC-1: log in with valid credentials" in fake.prompts[1] and "TypeScript" in fake.prompts[1]


def test_generate_report_writes_html_and_pdf():
    html_path, pdf_path = generate_report("https://example.test", "Inputs found: 2", "TC-1 valid login", "test('x')")
    html = open(html_path, encoding="utf-8").read()
    for part in ("https://example.test", "Inputs found: 2", "TC-1 valid login", "test('x')"):
        assert part in html
    with open(pdf_path, "rb") as f:
        assert f.read(5) == b"%PDF-"


def test_whole_graph_runs_offline(monkeypatch):
    page = FakePage("Username Password Login", inputs=2, buttons=1)
    monkeypatch.setattr(website_analyzer, "sync_playwright", fake_playwright(page))
    monkeypatch.setattr(graph, "llm", FakeLLM("TC-1 valid login"))
    result = graph.graph.invoke(empty_state())
    assert result["test_cases"] == "TC-1 valid login"
    assert result["playwright_code"] == "TC-1 valid login"
    assert result["report_path"] == "reports/test_report.pdf"
    for f in ("reports/homepage.png", "reports/test_report.html", "reports/test_report.pdf"):
        assert open(f, "rb").read(1)
