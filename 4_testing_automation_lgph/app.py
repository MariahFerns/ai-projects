import streamlit as st
from graph import graph
import os

st.title("AI testing Agent")

url = st.text_input("Enter Website URL", "https://opensource-demo.orangehrmlive.com/web/index.php/auth/login")

if st.button("Generate Test Output"):
    state = {
        "url": url,
        "website_summary": "",
        "test_cases":"",
        "playwright_code":"",
        "report_path":"",
        "screenshot_path":""
    }

    with st.spinner("Analyzing and generating test report..."):
        result = graph.invoke(state)

    st.success("Analysis Completed")

    ### screenshot logic

    st.subheader("Website Screenshot")

    if os.path.exists("reports/homepage.png"):
        st.image("reports/homepage.png", 
                 caption="Captured as part of test case", 
                 use_container_width=True)

    st.subheader("Website Analysis")
    st.text(result["website_summary"])

    st.subheader("Generated test cases")
    st.text(result["test_cases"])

    st.subheader("Generated Playwright Script")
    st.code(result["playwright_code"], language="typescript")

    st.success(f"PDF report generated: {result['report_path']}")
