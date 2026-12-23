NO_TEST_CASES = ("(none: the page has no inputs or buttons. Write smoke tests: the page loads, "
                 "and its title, main headings and links are visible)")


def generate_playwright_code(state, llm):
    # a simple page skips the test-case step (graph.route_after_analyze), so there may be none
    test_cases = state.get("test_cases") or NO_TEST_CASES
    prompt = f"""
            Generate Playwright TypeScript test code for these test cases.

            The page, as the analyzer saw it (its selectors and the messages it really shows):
            {state["website_summary"]}

            Test Cases: 
            {test_cases}

            Rules:
            - Open the exact URL above.
            - Find elements with the selectors listed above (prefer id, data-test, then name). Don't invent others.
            - Assert an exact message only if it appears in the page text or the observed messages above.
              Otherwise assert what you can know: an error element is visible, or the URL did not change.

            Return code only.
            """
    state["playwright_code"] = llm.invoke(prompt).text  # .text: Gemini returns content as a list of parts
    return state
