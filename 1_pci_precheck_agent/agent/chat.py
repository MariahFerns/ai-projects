"""Chat about a review: questions and follow-up questions, answered by a tool-calling agent.

Built with LangChain's create_agent (a LangGraph agent loop): the LLM reads the conversation, decides
which tool(s) to call, reads the results and answers, repeating until it can answer. Tools:
    search_documents      search this review's uploaded files (the PGVector evidence collection)
    search_pci_standard   search the PCI DSS v4.0.1 standard, optionally inside one requirement
    get_review_results    the review's verdicts, reasons, quotes, assessor ratings and client report

Follow-ups work because the conversation is the agent's state (a list of messages) and that state is saved
by the same Postgres checkpointer as the reviews, under its own thread id "<review thread_id>:chat". Each
new question is added to the saved messages, so "where does it say that?" can refer to the last answer.
The chat also survives app restarts. Long chats are summarised (SummarizationMiddleware) so the prompt
stays within Groq's token limits.

Which review a question is about is NOT left to the LLM: it's passed as runtime context (ChatContext) and
the tools read it from there, so the agent can only ever see the open review's data.
Every chat turn is traced in Langfuse in the same session as its review.
"""

from dataclasses import dataclass
from functools import lru_cache

from langchain.agents import create_agent
from langchain.agents.middleware import (ModelCallLimitMiddleware, ModelRetryMiddleware,
                                         SummarizationMiddleware, ToolCallLimitMiddleware)
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent import lookups
from agent.limits import EmptyAnswerMiddleware, TokenBudgetMiddleware
from agent.llm import retryable_model_error
from components import guardrails, tracing
from config import (CHAT_KEEP_MESSAGES, CHAT_SEARCH_K, CHAT_SUMMARY_TRIGGER_TOKENS, CHAT_TOKEN_BUDGET,
                    CHAT_TOOL_CALL_LIMIT, llm)
from storage import pg_records as records
from storage.postgres_store import get_checkpointer

SYSTEM_PROMPT = """You help a PCI DSS assessor understand one evidence review: the documents the client
submitted, the agent's precheck results for them, and what the PCI DSS v4.0.1 standard requires.

Rules:
- Use the tools to look things up. Don't answer from memory about the documents or the results.
- For what the client's documents say: search_documents. For verdicts, reasons and the client report:
  get_review_results. For what PCI DSS requires: search_pci_standard (pass the requirement number when known).
  For how the client can fix a gap or what good evidence looks like: search_remediation_playbook.
- Cite where facts come from in plain words, e.g. "(isp_outdated.pdf, page 1)" for documents and
  "(PCI DSS 12.1.2)" for the standard. Don't use bracket markers like 【1】 or [1].
- If the documents or the standard don't say, say so plainly. Never invent text, dates or names.
- Follow-up questions refer to earlier turns ("that check", "it"): resolve them from the conversation.
- Keep answers short and specific."""


@dataclass
class ChatContext:
    """Passed with every call (not chosen by the LLM): which review this chat belongs to."""
    thread_id: str


# ---------- tools ----------
# Each tool's docstring is what the LLM reads to decide when and how to call it.
# runtime: ToolRuntime is filled in by LangChain (hidden from the LLM); runtime.context is the ChatContext.
# The work itself is in agent/lookups.py, shared with the MCP server (mcp_server/server.py), so the chat
# and any MCP client get the same answers from the same code.

@tool
def search_documents(query: str, runtime: ToolRuntime[ChatContext]) -> str:
    """Search the documents the client uploaded for this review. Returns the most relevant passages,
    each with its file name and location. Use it for any question about what the documents say."""
    return lookups.evidence_passages(runtime.context.thread_id, query, CHAT_SEARCH_K)


@tool
def search_pci_standard(query: str = "", requirement: str | None = None) -> str:
    """Search the PCI DSS v4.0.1 standard. Give `requirement` (e.g. "12.10" or "12.1.2") to search only that
    requirement's text; leave it empty to search the whole standard. `query` says what to look for; it can
    be left empty when a requirement is given."""
    return lookups.standard_passages(query, requirement, CHAT_SEARCH_K)


@tool
def get_review_results(runtime: ToolRuntime[ChatContext], precheck_id: str | None = None) -> str:
    """Get this review's precheck results: each check's verdict, reason, evidence quote and location, the
    assessor's rating, the overall status and the client report. Give `precheck_id` (e.g. "ISP-02") for one
    check in detail; leave it empty for a summary of all checks."""
    # The chat's users are the assessors, so their own ratings are included (the MCP server leaves them out)
    return lookups.review_results_text(runtime.context.thread_id, precheck_id, include_assessor_rating=True)


@tool
def search_remediation_playbook(query: str, precheck_id: str | None = None) -> str:
    """Search the remediation playbook: for each precheck, what good evidence looks like, common gaps, how the
    client fixes them and example wording. Give `precheck_id` (e.g. "ISP-02") to get that precheck's guidance."""
    return lookups.playbook_text(query, 3, precheck_id=precheck_id)


TOOLS = [search_documents, search_pci_standard, get_review_results, search_remediation_playbook]


# ---------- the agent ----------


def chat_middleware(model=llm) -> list:
    """The chat's summarising, retries and limits (also used by scripts/test_agent_limits.py with a fake model)."""
    return [
        # When the history grows past the trigger, older turns are replaced by an LLM-written summary;
        # the most recent messages are always kept as they are
        SummarizationMiddleware(model=model, trigger=("tokens", CHAT_SUMMARY_TRIGGER_TOKENS),
                                keep=("messages", CHAT_KEEP_MESSAGES)),
        # Retry the LLM call on the errors above, waiting longer each time (1 s, 2 s, 4 s, ...)
        ModelRetryMiddleware(max_retries=3, retry_on=retryable_model_error, initial_delay=2.0),
        # At most 8 LLM calls per question, so a confused agent can't loop forever calling tools
        ModelCallLimitMiddleware(run_limit=8),
        # At most CHAT_TOOL_CALL_LIMIT tool calls per question: further calls aren't run, and the model
        # is told so ("continue"), so it answers from what it already has instead of searching again
        ToolCallLimitMiddleware(run_limit=CHAT_TOOL_CALL_LIMIT, exit_behavior="continue"),
        # And at most CHAT_TOKEN_BUDGET tokens per question (agent/limits.py)
        TokenBudgetMiddleware(CHAT_TOKEN_BUDGET),
        # A reply with no text is asked for once more, so the assessor never sees a blank answer
        EmptyAnswerMiddleware(),
    ]


@lru_cache(maxsize=1)  # built once per process; the conversation itself lives in the checkpointer
def get_chat_agent():
    return create_agent(
        model=llm,
        tools=TOOLS,
        system_prompt=SYSTEM_PROMPT,
        context_schema=ChatContext,
        checkpointer=get_checkpointer(),  # saves each chat's messages in Postgres (follow-ups, restarts)
        middleware=chat_middleware(),
    )


def chat_thread(thread_id: str) -> str:
    """The chat's own checkpoint thread, next to (not inside) the review's."""
    return f"{thread_id}:chat"


def ask(thread_id: str, question: str) -> dict:
    """One chat turn. Returns {"answer": str, "tools": [{"name", "args"}]} (the tools used for THIS answer),
    "context" (what those tools returned, joined: scripts/eval_chat.py checks every citation against it),
    plus "refused" or "redactions" when a guardrail acted.

    Input rail: a message that tries to give the assistant new instructions is refused before the LLM sees it.
    Output rail: card numbers and other clients' names are removed from the answer (the chat is used by
    assessors, so internal notes such as ratings may stay: audience "internal")."""
    gate = guardrails.check_input(question)
    if not gate["allowed"]:
        guardrails.log_event("input_refused", "refused", thread_id=thread_id,
                             detail={"where": "review_chat", "patterns": gate["patterns"], "score": gate["score"]})
        return {"answer": gate["reason"], "tools": [], "context": "", "refused": True}
    config = tracing.run_config(chat_thread(thread_id), source="chat", session_id=thread_id, run_name="review_chat")
    result = get_chat_agent().invoke({"messages": [HumanMessage(question)]}, config,
                                     context=ChatContext(thread_id=thread_id))
    messages = result["messages"]
    # This turn = everything after the last question
    last_question = max(i for i, m in enumerate(messages) if isinstance(m, HumanMessage))
    turn = messages[last_question + 1:]
    tools_used = [{"name": c["name"], "args": c["args"]} for m in turn if isinstance(m, AIMessage) for c in m.tool_calls]
    organisation = (records.get_run(thread_id) or {}).get("classification", {}) or {}
    safe = guardrails.check_output(messages[-1].content, organisation=organisation.get("organisation"),
                                   audience="internal")
    if safe["problems"]:
        guardrails.log_event("output_redacted", "redacted", thread_id=thread_id,
                             detail={"where": "review_chat", "problems": safe["problems"]})
    context = "\n\n".join(str(m.content) for m in turn if isinstance(m, ToolMessage))
    return {"answer": safe["text"], "tools": tools_used, "context": context, "redactions": safe["problems"]}


def history(thread_id: str) -> list[dict]:
    """The conversation so far, for display: [{"role": "user"/"assistant", "content": str}]."""
    state = get_chat_agent().get_state({"configurable": {"thread_id": chat_thread(thread_id)}})
    shown = []
    for m in state.values.get("messages", []):
        if isinstance(m, HumanMessage):
            shown.append({"role": "user", "content": m.content})
        elif isinstance(m, AIMessage) and m.content and not m.tool_calls:  # final answers, not tool requests
            shown.append({"role": "assistant", "content": m.content})
        # ToolMessages (raw tool output) aren't shown; the app lists the tools used per answer instead
    return shown


def clear(thread_id: str) -> None:
    """Forgets this review's chat (deletes the chat thread's checkpoints)."""
    get_checkpointer().delete_thread(chat_thread(thread_id))


