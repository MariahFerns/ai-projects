def generate_playwright_code(state, llm):
    prompt = f"""
            Generate Playwright TypeScript test code for these test cases.

            Test Cases: 
            {state["test_cases"]}  

            Return code only.
            """
    state["playwright_code"] = llm.invoke(prompt).text  # .text: Gemini returns content as a list of parts
    return state

