def generate_test_cases(state, llm):
    prompt = f"""
                You are a QA engineer. Generate 10 functional, negative and edge test cases for this website.

                {state["website_summary"]}
            """    
    state["test_cases"] = llm.invoke(prompt).text  # .text: Gemini returns content as a list of parts    
    return state