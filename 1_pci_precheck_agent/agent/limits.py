"""Limits for the tool-calling agents (the review chat, the thumbs-down analysis): how much one question may cost.

ModelCallLimitMiddleware (LangChain) already caps the LLM calls per question, and ToolCallLimitMiddleware
the tool calls. Neither looks at tokens, and a call's size grows with every tool result it carries, so
8 calls can cost 10k tokens or 60k. TokenBudgetMiddleware adds that cap: before each LLM call it adds up
the tokens this question's calls have used so far (the usage the provider reported on each answer) and,
once past the budget, ends the run with a short message instead of calling the LLM again.
Not used in the review graph: its steps are fixed, so it can't loop.

EmptyAnswerMiddleware: GPT-OSS can end a turn with no text and no tool call (all its output went to reasoning;
seen once in the chat eval of 2026-12-26). The assessor would see a blank answer, so the call is made once more
with a nudge (not saved in the conversation), and a second empty answer becomes a plain "ask again".
"""

from langchain.agents.middleware import AgentMiddleware, ModelResponse, hook_config
from langchain_core.messages import AIMessage, HumanMessage


def tokens_this_question(messages: list) -> int:
    """Tokens used by the LLM calls since the last question (input + output, as the provider reported them)."""
    asked = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    since = asked[-1] + 1 if asked else 0
    return sum((m.usage_metadata or {}).get("total_tokens", 0)
               for m in messages[since:] if isinstance(m, AIMessage))


class TokenBudgetMiddleware(AgentMiddleware):
    """Ends the agent's run once this question's LLM calls have used `budget` tokens."""

    def __init__(self, budget: int, message: str | None = None):
        super().__init__()
        self.budget = budget
        self.message = message or ("I stopped before answering fully: this question used up its token budget. "
                                   "Ask something narrower, or one thing at a time.")

    @hook_config(can_jump_to=["end"])
    def before_model(self, state, runtime):
        used = tokens_this_question(state["messages"])
        if used >= self.budget:
            return {"jump_to": "end", "messages": [AIMessage(self.message,
                                                             response_metadata={"stopped": "token_budget",
                                                                                "tokens_used": used})]}
        return None


EMPTY_ANSWER = "I couldn't put an answer together this time. Please ask again, or ask one thing at a time."


def _is_empty(response) -> bool:
    last = response.result[-1] if response.result else None
    text = last.content if isinstance(last, AIMessage) and isinstance(last.content, str) else "x"
    return isinstance(last, AIMessage) and not last.tool_calls and not text.strip()


class EmptyAnswerMiddleware(AgentMiddleware):
    """A final answer with no text is asked for once more; still empty, it becomes EMPTY_ANSWER."""

    def wrap_model_call(self, request, handler):
        response = handler(request)
        if not _is_empty(response):
            return response
        nudge = HumanMessage("Answer the question now, in plain words, from what the tools returned.")
        response = handler(request.override(messages=[*request.messages, nudge]))
        if _is_empty(response):
            return ModelResponse(result=[AIMessage(EMPTY_ANSWER, response_metadata={"stopped": "empty_answer"})],
                                 structured_response=response.structured_response)
        return response
