def generate_playwright_code(state, llm):
    prompt = f"""
            Generate Playwright TypeScript test code for these test cases.

            The page, as the analyzer saw it (its selectors and the messages it really shows):
            {state["website_summary"]}

            Test Cases: 
            {state["test_cases"]}  

            Rules:
            - Open the exact URL above.
            - Find elements with the selectors listed above (prefer id, data-test, then name). Don't invent others.
            - Assert an exact message only if it appears in the page text or the observed messages above.
              Otherwise assert what you can know: an error element is visible, or the URL did not change.

            Return code only.
            """
    state["playwright_code"] = llm.invoke(prompt).text  # .text: Gemini returns content as a list of parts
    return state
