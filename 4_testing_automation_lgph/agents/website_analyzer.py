from playwright.sync_api import sync_playwright # helps export web page content
import os

# The form controls and buttons on the page, with what a test needs to find them
ELEMENTS_JS = """
() => [...document.querySelectorAll('input, textarea, select, button, [role=button]')]
  .filter(e => e.type !== 'hidden')
  .slice(0, 40)
  .map(e => ({
    tag: e.tagName.toLowerCase(),
    type: e.getAttribute('type') || '',
    id: e.id || '',
    name: e.getAttribute('name') || '',
    data_test: e.getAttribute('data-test') || e.getAttribute('data-testid') || '',
    placeholder: e.getAttribute('placeholder') || '',
    aria_label: e.getAttribute('aria-label') || '',
    text: (e.innerText || e.value || '').trim().slice(0, 40),
  }))
"""
SUBMIT = "button[type=submit], input[type=submit], form button"
TEXT_INPUTS = "input[type=text], input[type=email], input[type=password], input:not([type])"


def format_elements(elements):
    """One line per element: tag, then only the attributes it has. e.g. 'input type=password id=password'."""
    lines = []
    for e in elements:
        attrs = " ".join(f"{k}={v!r}" if " " in v else f"{k}={v}"
                         for k, v in e.items() if k != "tag" and v)
        lines.append(f"- {e['tag']} {attrs}".rstrip())
    return "\n".join(lines) or "(none)"


def new_lines(before, after):
    """Lines of page text that appeared after an action (error messages, confirmations)."""
    seen = {line.strip() for line in before.splitlines()}
    return [line.strip() for line in after.splitlines() if line.strip() and line.strip() not in seen]


def probe_submit(page, url, fill_wrong):
    """Submit the page's first form (empty, or with wrong values) and report what appeared, then reload.
    Returns '' if the page has no submit button."""
    button = page.locator(SUBMIT).first
    if page.locator(SUBMIT).count() == 0:
        return ""
    before = page.locator("body").inner_text()
    if fill_wrong:
        inputs = page.locator(TEXT_INPUTS)
        for i in range(inputs.count()):
            field = inputs.nth(i)
            if field.is_visible():
                field.fill("wrong_password_1" if field.get_attribute("type") == "password" else "wrong_user")
    button.click(timeout=5000)
    page.wait_for_timeout(1500)
    after_url = page.url
    appeared = new_lines(before, page.locator("body").inner_text())[:5]
    page.goto(url, wait_until="networkidle", timeout=60000)  # back to the start for the next probe
    what = "wrong values in every text field" if fill_wrong else "every field empty"
    seen = "; ".join(f'"{t}"' for t in appeared) or "no new text"
    moved = f", URL became {after_url}" if after_url.rstrip("/") != url.rstrip("/") else ", URL unchanged"
    return f"- Submitted with {what}: {seen}{moved}"


def analyze_website(state):

    url = state["url"]

    os.makedirs("reports", exist_ok=True) # create folder if it exists then ok else make it

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True) # here we directly call chromium, selenium need to define the browser driver and call it

        page = browser.new_page(
            viewport={
                "width":1440,
                "height": 900
            }
        )

        # go to page
        page.goto(
            url,
            wait_until="networkidle", # page take long time to respond, wait until network time out
            timeout=60000
        )

        # take screenshot
        page.screenshot(
            path="reports/homepage.png",
            full_page=True
        )

        # analyze body of page
        body_text = page.locator("body").inner_text()

        # get inputs
        inputs = page.locator("input").count()

        # get buttons
        buttons = page.locator("button").count()

        # the selectors a test can use, and the messages the page really shows (the first evaluation found
        # that most failing tests had guessed them)
        elements = format_elements(page.evaluate(ELEMENTS_JS))
        probes = []
        for fill_wrong in (False, True):
            try:
                probes.append(probe_submit(page, url, fill_wrong))
            except Exception as e:  # a probe is a bonus: never fail the analysis over it
                probes.append(f"- Probe failed: {type(e).__name__}")
        observed = "\n".join(p for p in probes if p) or "(no form with a submit button)"

        browser.close()

    # a page with nothing to type into or click goes straight to the code step (graph.route_after_analyze)
    state["is_simple"] = inputs == 0 and buttons == 0

    # create state, restrict to 3000 characters of page text
    state["website_summary"] = f"""
                                URL: {url}

                                Inputs found: {inputs}

                                Buttons found: {buttons}

                                Form controls and buttons:
{elements}

                                Observed when the form was submitted:
{observed}

                                Content:
                                {body_text[:3000]}
                                """
    return state
