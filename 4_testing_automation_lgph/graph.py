import os
from dotenv import load_dotenv
from langgraph.graph import StateGraph, END
from langchain_google_genai import ChatGoogleGenerativeAI

from state import TestState
from agents.playwright_generator import generate_playwright_code
from agents.test_case_generator import generate_test_cases
from agents.website_analyzer import analyze_website

from report_generator import generate_report

load_dotenv()

llm = ChatGoogleGenerativeAI(
    model = "gemini-2.5-flash",
    google_api_key = os.getenv("GOOGLE_API_KEY"),
    temperature=0
)

def tc_node(state):
    return generate_test_cases(state, llm)

def code_node(state):
    return generate_playwright_code(state, llm)

def report_node(state):
    html_path, pdf_path = generate_report(
        state["url"],
        state["website_summary"],
        state["test_cases"],
        state["playwright_code"],
        )
    state["report_path"] = pdf_path

    return state


builder = StateGraph(TestState)
builder.add_node("analyze", analyze_website)
builder.add_node("testcases", tc_node)
builder.add_node("code", code_node)
builder.add_node("report", report_node)

def route_after_analyze(state):
    # a flag set by the analyzer, not a word in the summary: the summary always starts with the URL line, so the
    # old check (summary starts with "Simple") never fired
    if state.get("is_simple"):
        return "code"
    else:
        return "testcases"


builder.set_entry_point("analyze")
builder.add_conditional_edges("analyze", route_after_analyze, {"testcases": "testcases", "code":"code"})
builder.add_edge("testcases", "code") # if testcases node executes successfully then only trigger next node
builder.add_edge("code", "report")
builder.add_edge("report", END)

graph = builder.compile()




