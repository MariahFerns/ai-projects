### import

import streamlit as st
# import pandas as pd
import time
import random
import os

from dotenv import load_dotenv
from fraud_rules import compute_fraud_score, get_risk, next_step, parse_amount

from langchain_groq import ChatGroq
from langgraph.graph import END # to define end of the flow
from langgraph.graph import StateGraph
from typing import TypedDict, List, Dict, Any
# TypedDict: checks that value matches the datatype of variable on the fly. run time validation of type checking
# name: str
# age: int


### LLM setup

load_dotenv()  # API keys come from .env (see .env.example), never from the code

GROQ_KEY = os.getenv("GROQ_API_KEY")

llm = None
if GROQ_KEY:
    llm = ChatGroq(
                model_name="openai/gpt-oss-120b",
                # model_name = "llama-3.3-70b-versatile", # llama removed from groq supported models
                groq_api_key=GROQ_KEY)


def ask_llm(prompt):
    if llm is None:
        return "Configure GROQ_API_KEY & LLM correctly"
    return llm.invoke(prompt).content

#### UI config

st.set_page_config(page_title="Fraud Monitoring", layout="wide")


#### state(langgraph ....BotState is not normal python class)
### It's TypedDict that defines shared state (memory management) flowing between nodes in graph
### define how flow between nodes in the graph occurs -> class used with TypeDict for shared memory
### total=False: in shared memory -> ensure nothing exists and there are no typechecking error. ensures nothing exists before initial state
##                                   if not put, then every field like user_input etc. becomes mandatory to provide right from initial state

class BotState(TypedDict, total=False):
    user_input: str
    transactions: List[Dict[str, Any]] # list of dict with string keys and Any value
     # [{
     #     "txn_id": "abc123",
     #     "amount": 7000,
     #     "merchant": "Croma Electronics",
     #     "location":
     # }]
    amount: float
    fraud_score: float
    risk: str
    alert:str


### helper function

### fraud score logic

### define risk logic

### random input
def generate_txn():
    samples = [
        "Pay 50000 to abc vendor",
        "Tansfer 100000 to an offshore account",
        "Transfer 120000 to crypto wallet",
        "Pay 2000 as subscription fees",
        "Transfer 50000"
    ]

    return random.choice(samples) # pick up random samples from the data



### Langgraph node

### node 1: process transaction

def node_process(state: BotState) -> BotState:
    text = state["user_input"]
    history = state.get("transactions",[])

    amount = parse_amount(text)
    score = compute_fraud_score(text, amount, history)
    risk = get_risk(score)

    state["amount"] = amount
    state['fraud_score'] = score
    state["risk"] = risk

    return state

### node 2 : HITL (human in the loop)

def node_hitl(state: BotState) -> BotState:
    state["alert"] = "Escalate to human for fraud review"

    return state

### routing logic

def route(state: BotState):
    return next_step(state["risk"])  # "hitl" or "end", the keys of the edge map below


### build graph

builder = StateGraph(BotState)

builder.add_node("process", node_process)
builder.add_node("hitl", node_hitl)

builder.set_entry_point("process")

builder.add_conditional_edges(
    "process", # start with process node
    route,     # then route based on condition
    {
        "hitl": "hitl",
        "end": END
    }
)

graph = builder.compile()


### session state

if "transactions" not in st.session_state:
    st.session_state.transactions = []

if "explanations" not in st.session_state:
    st.session_state.explanations = {}

### UI Header

st.title("REAL TIME PAYMENT FRAUD MONITORING")

col1, col2, col3 = st.columns(3)

txns = st.session_state.transactions  # retrieve history transactions

total_volume = sum(t["amount"] for t in txns) if txns else 0

high_risk = sum(1 for t in txns if t["risk"] == "HIGH")
medium_risk = sum(1 for t in txns if t["risk"] == "MEDIUM")

col1.metric("Total volume", f"{int(total_volume):,}") # : as can be multiple
col2.metric("High risk", high_risk)
col3.metric("Medium risk", medium_risk)


### stream control

run = st.toggle("Start Live Stream")

### real time stream

if run:
    for _ in range(10): # pick sample msgs
        msg = generate_txn()

        state = {
            "user_input": msg,
            "transactions": st.session_state.transactions
        }

        state = graph.invoke(state)

        txn = {
            "id": len(st.session_state.transactions),
            "text": msg,
            "amount": state["amount"],
            "score": state["fraud_score"],
            "risk": state["risk"]
        }

        st.session_state.transactions.append(txn)

        time.sleep(1) # before updating next txn wait

### Display transactions

st.subheader("Live Transactions")

for txn in reversed(st.session_state.transactions): # show first txn first
    color = {
        "HIGH": "🔴",
        "MEDIUM": "🟠",
        "LOW": "🟢"
    }[txn["risk"]]

    with st.container():
        col1, col2, col3, col4 = st.columns([3,1,1,1]) # col1 has 3 values, rest 1

        col1.write(f"{color}{txn['text']}")
        col2.write(f"{int(txn['amount']):,}") # : as can be multiple
        col3.write(f"{txn['score']}")

        ### explain button

        explain_pressed = col4.button("Explain", key = f"btn_{txn['id']}")

        if explain_pressed:
            with st.spinner("Analyzing...."):
                prompt = f"""
                        You are a fraud analyst. 

                        Transaction:
                        {txn}

                        Risk Level:
                        {txn['risk']}

                        Fraud Score:
                        {txn['score']}

                        Instructions:
                        - If risk is LOW -> say transaction appears safe
                        - If risk is MEDIUM -> explain concerns
                        - If risk is HIGH -> explain fraud indicators and recommend escalation

                        Output:
                        - Summary in 2 lines
                        - Key Signals
                        - Recommended action (MUST align with risk level)
                        """
                
                explanation = ask_llm(prompt)
                st.session_state.explanations[txn["id"]] = explanation

        # shown on every rerun, not only right after the click (it's kept in session state)
        if txn["id"] in st.session_state.explanations:
            st.info(st.session_state.explanations[txn["id"]])



