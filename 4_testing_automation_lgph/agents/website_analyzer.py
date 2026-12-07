from playwright.sync_api import sync_playwright # helps export web page content
import os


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

        browser.close()

    # create state, restrict to 3000 words
    state["website_summary"] = f"""
                                URL: {url}

                                Inputs found: {inputs}

                                Buttons found: {buttons}

                                Content: 
                                {body_text[:3000]}
                                """
    return state

