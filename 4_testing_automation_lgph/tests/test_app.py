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
    """A page with optional form: clicking submit shows `error` (and the text is reset by goto)."""
    def __init__(self, text, inputs, buttons, elements=(), error=None):
        self.start_text, self.text = text, text
        self.counts = {"input": inputs, "button": buttons}
        self.elements, self.error = list(elements), error
        self.visited, self.url, self.filled = None, None, []

    def goto(self, url, **kwargs):
        self.visited = self.url = url
        self.text = self.start_text

    def evaluate(self, js):
        return self.elements

    def wait_for_timeout(self, ms):
        pass

    def _submit(self, timeout=None):
        self.text = self.start_text + "\n" + self.error

    def _field(self, i):
        return SimpleNamespace(is_visible=lambda: True, get_attribute=lambda name: "password" if i else "text",
                               fill=lambda value: self.filled.append(value))

    def screenshot(self, path, full_page):
        with open(path, "wb") as f:
            f.write(b"\x89PNG fake")

    def locator(self, selector):
        if selector == "body":
            return SimpleNamespace(inner_text=lambda: self.text)
        if selector == website_analyzer.SUBMIT:
            n = 1 if self.error else 0
            return SimpleNamespace(count=lambda: n, first=SimpleNamespace(click=self._submit))
        if selector == website_analyzer.TEXT_INPUTS:
            return SimpleNamespace(count=lambda: 2, nth=self._field)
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
    assert graph.route_after_analyze({"website_summary": "URL: https://example.test", "is_simple": True}) == "code"
    assert graph.route_after_analyze({"website_summary": "URL: https://example.test", "is_simple": False}) == "testcases"
    assert graph.route_after_analyze({"website_summary": "Simple"}) == "testcases"  # no flag: the full path


def test_simple_page_goes_straight_to_code(monkeypatch):
    # the "Simple" shortcut used to check the summary's first word, which is always "URL:", so it never fired
    page = FakePage("About us. We make tea.", inputs=0, buttons=0)
    monkeypatch.setattr(website_analyzer, "sync_playwright", fake_playwright(page))
    fake = FakeLLM("test('page loads', async ({ page }) => {});")
    monkeypatch.setattr(graph, "llm", fake)
    result = graph.graph.invoke(empty_state("https://example.test/about"))
    assert result["is_simple"] is True
    assert len(fake.prompts) == 1  # the code step only: no test-case call
    assert "smoke tests" in fake.prompts[0]
    assert result["test_cases"] == "" and result["playwright_code"].startswith("test('page loads'")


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
    assert "(no form with a submit button)" in s


def test_analyze_website_lists_selectors_and_real_messages(monkeypatch):
    elements = [{"tag": "input", "type": "text", "id": "user-name", "name": "", "data_test": "username",
                 "placeholder": "Username", "aria_label": "", "text": ""},
                {"tag": "button", "type": "submit", "id": "", "name": "", "data_test": "", "placeholder": "",
                 "aria_label": "", "text": "Log in"}]
    page = FakePage("Swag Labs", inputs=2, buttons=1, elements=elements, error="Epic sadface: Username is required")
    monkeypatch.setattr(website_analyzer, "sync_playwright", fake_playwright(page))
    s = website_analyzer.analyze_website(empty_state())["website_summary"]
    assert "- input type=text id=user-name data_test=username placeholder=Username" in s
    assert "- button type=submit text='Log in'" in s
    assert 'Submitted with every field empty: "Epic sadface: Username is required", URL unchanged' in s
    assert "Submitted with wrong values in every text field" in s
    assert page.filled == ["wrong_user", "wrong_password_1"]


def test_new_lines_and_format_elements():
    assert website_analyzer.new_lines("Login\nUser", "Login\nUser\n Error: wrong password \n") == ["Error: wrong password"]
    assert website_analyzer.format_elements([]) == "(none)"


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
    assert "URL: https://example.test/login" in fake.prompts[1]  # the code prompt sees the page too


def test_generate_report_writes_html_and_pdf():
    html_path, pdf_path = generate_report("https://example.test", "Inputs found: 2", "TC-1 valid login", "test('x')")
    html = open(html_path, encoding="utf-8").read()
    for part in ("https://example.test", "Inputs found: 2", "TC-1 valid login", "test('x')"):
        assert part in html
    with open(pdf_path, "rb") as f:
        assert f.read(5) == b"%PDF-"


def test_report_handles_markup_characters():
    # ReportLab reads Paragraph text as markup: these used to stop the PDF build
    cases = "TC-1: age < 18 is refused\nTC-2: name 'Tom & Jerry' is kept\nTC-3: <script> is shown as text"
    code = "const users: Array<string> = [];"
    html_path, pdf_path = generate_report("https://example.test/?a=1&b=2", "Inputs found: 1", cases, code)
    html = open(html_path, encoding="utf-8").read()
    assert "age &lt; 18" in html and "Tom &amp; Jerry" in html and "&lt;script&gt;" in html and "<script>" not in html
    assert "Array&lt;string&gt;" in html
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
