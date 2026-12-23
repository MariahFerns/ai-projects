# AI Testing Agent
[![CI](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml/badge.svg)](https://github.com/MariahFerns/ai-projects/actions/workflows/testing-agent.yml)

A Streamlit app that takes a website URL, inspects the page with Playwright, and uses Gemini to write test cases and a Playwright test script. It saves the results as an HTML and a PDF report.

The steps are wired together as a LangGraph workflow.

## Impact

**Measured** (one run on a public demo login page):
- From one URL: **10 test cases** (functional, negative and edge), **10 Playwright tests in about 200 lines of TypeScript**, a full-page screenshot, and an HTML and PDF report.
- **Quality:** 12 tests (the whole flow with a fake LLM and a fake browser, plus the evaluation's checks) run in CI on every push.

**Evaluated** on 4 public practice sites, by running what it generates against the live sites (see [Evaluation](#evaluation)):
- **37 of 40 generated Playwright tests passed against the real pages (92.5%)**, up from 31 of 39 (79%) in the first run: 10 of 10 on two sites, 9 of 10 and 8 of 10 on the others. Every generated suite loaded and opened the right site.
- **The fix came from the evaluation:** 7 of the first run's 8 failures had guessed an error message the agent never saw. The analyzer now lists the form's selectors and submits the form once empty and once with wrong values, recording the real messages. saucedemo went from 4 of 10 to 10 of 10.
- About **5,000 Gemini tokens per page**, and 15–26 seconds for three of the four sites.

**Estimated time saved per page** (from the assumptions below; put in your own numbers):

| | By hand | With the agent |
|---|---|---|
| Write 10 test cases for a page | ~1.5 h | generated |
| Automate them in Playwright | ~3 h | ~1 h to review and fix the script |
| **Total** | **~4.5 h** | **~1 h** |

About **3.5 hours saved per page (around 75%)**. The generated script still needs a review: in the evaluation, about 1 test in 5 needed its expected text or behaviour corrected.

## How it works

```
analyze ──► testcases ──► code ──► report ──► END
   └──────────(if summary starts with "Simple")──┘
```

| Node | File | What it does |
|---|---|---|
| `analyze` | [agents/website_analyzer.py](agents/website_analyzer.py) | Opens the URL in headless Chromium (1440×900), takes a full-page screenshot (`reports/homepage.png`), counts `<input>` and `<button>` elements, and lists every form control and button with its id, name, `data-test` and placeholder. It then submits the first form twice, once empty and once with wrong values in every text field, and records the messages that appear and whether the URL changed. All of this, plus the first 3,000 characters of page text, goes into `website_summary`. **Note:** it really clicks the form's submit button, so point it only at pages where that's harmless (a test or staging site). |
| `testcases` | [agents/test_case_generator.py](agents/test_case_generator.py) | Asks Gemini for 10 functional, negative and edge test cases based on the summary. |
| `code` | [agents/playwright_generator.py](agents/playwright_generator.py) | Asks Gemini to turn the test cases into Playwright **TypeScript** test code, with the page summary: use the listed selectors, and assert an exact message only if it was seen on the page. |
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

## Evaluation

The tests use fakes. The evaluation runs the real agent (Gemini 2.5 Flash, real Chromium) on four public pages made for test-automation practice. It then runs the generated TypeScript unchanged with Node's `@playwright/test` against the live sites. A passing test proves the code works on the real page.

```powershell
cd eval\playwright; npm install; cd ..\..      # once: the test runner (@playwright/test 1.66.1)
python eval\run_eval.py                          # needs GOOGLE_API_KEY and Chromium
```

Results from the last run ([eval/results.json](eval/results.json)), next to the first run:

| Site | First run: passed | Now: generated | Now: passed on the live site |
|---|---|---|---|
| the-internet.herokuapp.com/login | 10 of 10 | 10 | **8** |
| demo.playwright.dev/todomvc | 9 of 10 | 10 | **10** |
| practicetestautomation.com (login) | 8 of 9 | 10 | **9** |
| saucedemo.com | 4 of 10 | 10 | **10** |
| **Total** | 31 of 39 (79%) | 40 | **37 (92.5%)** |

Also checked: every site got 10 test cases, including negative and edge cases. Every generated suite loaded, with no syntax or import errors, and opened the right URL. Each page used about 5,000 tokens. Three pages took 15-26 seconds; the first took 18 minutes once, and the log doesn't show why (the first run took about 1.5 minutes a page).

What changed. In the first run the analyzer read only the page's text before anyone typed anything, so the agent never saw an error message and guessed them. 7 of its 8 failures were guesses, for example "Epic sadface: Username is required" with an extra full stop. Now the analyzer lists the form's selectors and submits the form empty and with wrong values, and the code prompt may assert only messages it has seen.

Why the 3 remaining tests failed:
- **the-internet, 2 failures:** the probe put wrong values in both fields and saw "Your username is invalid!". The agent then expected that message for a *valid* username with a wrong password, where the site says "Your password is invalid!". The probe taught it one real message, and it used it too widely. A probe per field (right username, wrong password) would cover it.
- **practice login, 1 failure:** after pressing Enter it expected the success page. That page didn't load within 5 seconds, the same failure as in the first run.

`python eval/run_eval.py --rescore` re-counts the saved answers without calling Gemini. It was used once: the new answers number their cases as `### **1. Negative Test Case: ...**`, which the counter first misread as 29 cases (it counted the numbered steps).

Limits: four pages, all small login or to-do pages, one run each. Gemini's answers vary between runs, so expect a few points either way. Free demo hosts can be slow to wake up, so the runner visits each site first and allows 60 s for page loads. The generated code itself isn't changed.

## Known limitations

- The `"Simple"` shortcut in `route_after_analyze` never fires, because the summary always starts with the URL line. Every run goes through `testcases`.
- The generated script is TypeScript, so you run it with Node's `@playwright/test`, not the Python Playwright installed here.
- The PDF is built with ReportLab `Paragraph`, which reads its text as markup. Test cases that contain `<`, `>` or `&` can break the PDF build, and line breaks are not kept.
