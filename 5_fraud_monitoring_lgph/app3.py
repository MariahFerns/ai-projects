### add langsmith monitoring


### import

import streamlit as st
import pandas as pd
import os

from dotenv import load_dotenv
from fraud_rules import compute_fraud_score, get_risk, parse_amount

from langchain_groq import ChatGroq
from langgraph.graph import END # to define end of the flow
from langgraph.graph import StateGraph
from typing import TypedDict, List, Dict, Any
# TypedDict: checks that value matches the datatype of variable on the fly. run time validation of type checking
# name: str
# age: int
from langchain_community.embeddings import HuggingFaceEmbeddings
from langchain_community.vectorstores import Chroma
from langchain_core.documents import Document


### LLM setup

load_dotenv()  # API keys come from .env (see .env.example), never from the code
GROQ_KEY = os.getenv("GROQ_API_KEY")

llm = None
if GROQ_KEY:
    llm = ChatGroq(             
                model_name="openai/gpt-oss-120b",
                # model_name = "llama-3.3-70b-versatile", # llama removed from groq supported models
                groq_api_key=os.environ["GROQ_API_KEY"])

########################################## call langsmith monitoring ##########################################
# just need to declare the variables and it automatically starts capturing, no need to add any code

if os.getenv("LANGCHAIN_API_KEY"):  # from .env; without it the app runs without tracing
    os.environ["LANGCHAIN_TRACING_V2"] = "true"
    os.environ.setdefault("LANGCHAIN_PROJECT", "RTMS")
    ### OPTIONAL - where monitoring data needs to be sent
    os.environ.setdefault("LANGCHAIN_ENDPOINT", "https://api.smith.langchain.com")

##############################################################################################################################

def ask_llm(prompt):
    if llm is None:
        return "Configure GROQ_API_KEY & LLM correctly"
    return llm.invoke(prompt).content

#### UI config

st.set_page_config(page_title="Fraud Monitoring RAG", layout="wide")



#### RAG


# caching at UI level # download embedding model once and use it again and again
@st.cache_resource 
def get_embeddings():
    return HuggingFaceEmbeddings(model_name="sentence-transformers/all-MiniLM-L6-v2")


def build_vetorstore_from_dataframe(df):
    docs = [] # to store langchain document objs

    # convert each row into Document chunk
    for _, row in df.iterrows():  # return 1 row at a time, _ is row index -> each row converted to Document page with pipe separated values
        docs.append(
            Document(
                page_content = " | ".join(
                    [str(v) for v in row.values]
                )
            )
        ) 

    return Chroma.from_documents(
        documents = docs,
        embedding = get_embeddings()
    )

def retrieve_context(query):
    if "vectordb" not in st.session_state:
        return ""

    docs = st.session_state.vectordb.similarity_search(
        query,
        k=3
    )

    return "\n\n".join(d.page_content for d in docs)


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
    retrieved_context: str # for data retrieved from source


### helper function

### fraud score logic

### define risk logic

### Langgraph node

### node 1: rag
# state - eg.contains Question and Ans: mandatory fields, BotState -> optional fields, typeddict
def node_rag(state):
    state["retrieved_context"] = retrieve_context(state["user_input"])
    return state


### node 2: process transaction
def node_process(state):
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

def node_hitl(state):
    state["alert"] = "Escalate to human for fraud review"

    return state

### routing logic

def route(state):
    if state["risk"] == "HIGH":
        return "hitl"
    return "end"


### build graph

builder = StateGraph(BotState)

builder.add_node("rag", node_rag)
builder.add_node("process", node_process)
builder.add_node("hitl", node_hitl)

builder.set_entry_point("rag")
builder.add_edge("rag", "process")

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

if "stream_df" not in st.session_state:
    st.session_state.stream_df = None

if "current_index" not in st.session_state:
    st.session_state.current_index = 0 # reset



### UI Header

st.sidebar.header("Live Transaction Feed")

source_type = st.sidebar.radio("Source Type", ["CSV", "WEB"])

if source_type == "CSV":
    file = st.sidebar.file_uploader("Upload Transaction CSV", type="csv")

    if file is not None:
        df = pd.read_csv(file)
        st.session_state.stream_df = df
        st.session_state.vectordb = build_vetorstore_from_dataframe(df)

        st.sidebar.success(f"{len(df)} rows loaded")
else:
    url = st.sidebar.text_input("Website URL")  # can pass Splunk url from UI

    if st.sidebar.button("Load Website") and url:
        tables = pd.read_html(url)

        df = tables[0]

        st.session_state.stream_df = df
        st.session_state.vectordb = build_vetorstore_from_dataframe(df)

        st.sidebar.success(f"{len(df)} rows loaded")


### dashbooard

st.title("REAL TIME PAYMENT FRAUD MONITORING")

col1, col2, col3 = st.columns(3)

txns = st.session_state.transactions  # retrieve history transactions

total_volume = sum(t["amount"] for t in txns) if txns else 0

high_risk = sum(1 for t in txns if t["risk"] == "HIGH")
medium_risk = sum(1 for t in txns if t["risk"] == "MEDIUM")

col1.metric("Total volume", f"{int(total_volume):,}") # : as can be multiple
col2.metric("High risk", high_risk)
col3.metric("Medium risk", medium_risk)

### stream control button logic

c1, c2, c3 = st.columns(3)

start = c1.button("Process Next Transaction")
auto = c2.button("Process All")
reset = c3.button("Reset")  

if reset: ### rerun everything
    st.session_state.transactions = []
    st.session_state.explanations = {}
    st.session_state.stream_df = None
    st.session_state.current_index = 0 
    st.rerun()



# process 1 transaction record 
def process_row(row):
        msg = str(row["description"]) if "description" in row else " | ".join(str(v) for v in row.values)   
        # take string desc else if data like Name: AMIT\nAmount:5000 then join     

        state = graph.invoke(
            {
                "user_input":msg,
                "transactions": st.session_state.transactions
            }
        )

        txn = {
            "id": len(st.session_state.transactions),
            "text": msg,
            "amount": state["amount"],
            "score": state["fraud_score"],
            "risk": state["risk"],
            "context": state.get("retrieved_context","")
        }

        st.session_state.transactions.append(txn)


# Define start logic: process only next transaction
if (start and 
    st.session_state.stream_df is not None and
    st.session_state.current_index < len(st.session_state.stream_df)
    ):

    row = st.session_state.stream_df.iloc[st.session_state.current_index] # iloc: indexed location
    process_row(row)
    st.session_state.current_index +=1 # process next transaction

    st.rerun()

# Define auto logic - procss all transactions
if (auto and 
    st.session_state.stream_df is not None 
    ):

    while st.session_state.current_index < len(st.session_state.stream_df):
        row = st.session_state.stream_df.iloc[st.session_state.current_index] # iloc: indexed location
        process_row(row)
        st.session_state.current_index +=1 # process next transaction

    st.rerun()  # redraw so the totals at the top include the new transactions


### alerts

st.subheader("Active alerts")

# display 5 high risk txns
for a in [
    x for x in txns if x["risk"] == "HIGH"
    ][-4:]: 
    st.error(f"{a['text']} | Score = {a['score']}")


### Display transactions

st.subheader("Live Transactions")

for txn in reversed(txns): # show first txn first
    color = {
        "HIGH": "🔴",
        "MEDIUM": "🟠",
        "LOW": "🟢"
    }[txn["risk"]]

    with st.container():
        col1, col2, col3, col4 = st.columns([5,1,1,1]) # col1 has 3 values, rest 1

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
                        {txn['text']}

                        Risk Level:
                        {txn['risk']}

                        Fraud Score:
                        {txn['score']}

                        Similar Transactions:
                        {txn['context']}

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

                if txn["id"] in st.session_state.explanations:
                    st.info(st.session_state.explanations[txn["id"]])



