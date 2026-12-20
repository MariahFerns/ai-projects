# AI Testing Agent
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml)

A Streamlit app that takes a website URL, inspects the page with Playwright, and uses Gemini to write test cases and a Playwright test script. It saves the results as an HTML and a PDF report.

The steps are wired together as a LangGraph workflow.

## Impact

**Measured** (one run on a public demo login page):
- From one URL: **10 test cases** (functional, negative and edge), **10 Playwright tests in about 200 lines of TypeScript**, a full-page screenshot, and an HTML and PDF report.
- **Quality:** 5 tests run the whole flow with a fake LLM and a fake browser in CI on every push.

**Estimated time saved per page** (from the assumptions below; put in your own numbers):

| | By hand | With the agent |
|---|---|---|
| Write 10 test cases for a page | ~1.5 h | generated |
| Automate them in Playwright | ~3 h | ~1 h to review and fix the script |
| **Total** | **~4.5 h** | **~1 h** |

About **3.5 hours saved per page (around 75%)**. The generated script still needs a review: see *Known limitations*.

## How it works

```
analyze ──► testcases ──► code ──► report ──► END
   └──────────(if summary starts with "Simple")──┘
```

| Node | File | What it does |
|---|---|---|
| `analyze` | [agents/website_analyzer.py](agents/website_analyzer.py) | Opens the URL in headless Chromium (1440×900), takes a full-page screenshot (`reports/homepage.png`), counts `<input>` and `<button>` elements, and keeps the first 3,000 characters of page text as `website_summary`. |
| `testcases` | [agents/test_case_generator.py](agents/test_case_generator.py) | Asks Gemini for 10 functional, negative and edge test cases based on the summary. |
| `code` | [agents/playwright_generator.py](agents/playwright_generator.py) | Asks Gemini to turn the test cases into Playwright **TypeScript** test code. |
| `report` | [report_generator.py](report_generator.py) | Writes `reports/test_report.html` (URL, analysis, test cases, code) and `reports/test_report.pdf` (URL and test cases). |

- [graph.py](graph.py) builds the graph and sets up the LLM (`gemini-2.5-flash`, temperature 0).
- [state.py](state.py) defines the shared `TestState` passed between nodes.
- [app.py](app.py) is the Streamlit UI. It shows the screenshot, analysis, test cases and generated script.

## Setup

1. Install the packages, then download Playwright's browsers:

   ```powershell
   pip install -r requirements.txt
   python -m playwright install chromium
   ```

   Only Chromium is used. `python -m playwright install` with no argument also downloads Firefox and WebKit.

2. Create a `.env` file in this folder:

   ```
   GOOGLE_API_KEY=your-gemini-api-key
   ```

## Run

```powershell
streamlit run app.py
```

Run it from this folder, because the reports are written to a relative `reports/` directory. The URL box defaults to the OrangeHRM demo login page.

## Output

| File | Contents |
|---|---|
| `reports/homepage.png` | Full-page screenshot of the site |
| `reports/test_report.html` | Full report |
| `reports/test_report.pdf` | Title, URL and test cases |

## Tests

```powershell
pip install pytest
python -m pytest -q tests
```

The tests replace Gemini with a fake LLM and Playwright with a fake browser, so they need no API key, no browser and no network. They cover the routing after `analyze`, the page summary (counts, the 3,000-character cap, the screenshot), the two LLM nodes, the HTML and PDF report, and a full run of the graph. CI runs them on every push that touches this folder ([`testing-agent.yml`](../.github/workflows/testing-agent.yml)), after a lint that fails only on real errors.

## Known limitations

- The `"Simple"` shortcut in `route_after_analyze` never fires, because the summary always starts with the URL line. Every run goes through `testcases`.
- The generated script is TypeScript, so you run it with Node's `@playwright/test`, not the Python Playwright installed here.
- The PDF is built with ReportLab `Paragraph`, which reads its text as markup. Test cases that contain `<`, `>` or `&` can break the PDF build, and line breaks are not kept.
