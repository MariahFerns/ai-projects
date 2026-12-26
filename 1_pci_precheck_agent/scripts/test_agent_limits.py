r"""The agents' limits, with a fake model (no LLM, no database): a confused agent that repeats the same call.

    .venv\Scripts\python scripts\test_agent_limits.py

The review chat (agent/chat.chat_middleware) and the thumbs-down analysis (thumbs_down_analysis.analysis_middleware)
are built with their real middleware around a fake chat model that asks for the same search every time.
Checks:
  - the chat runs at most CHAT_TOOL_CALL_LIMIT tool calls per question, and still ends with an answer;
  - the token budget ends a question once its calls have used CHAT_TOKEN_BUDGET tokens;
  - an empty final answer is asked for once more, and never reaches the assessor blank;
  - the analysis stops a repeated tool at ANALYSIS_TOOL_CALL_LIMIT, and its final ThumbsDownAnalysis (itself a
    tool call) still gets through.
The tools are stand-ins with the real names, so nothing is searched.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from langchain.agents import create_agent  # noqa: E402
from langchain.agents.structured_output import ToolStrategy  # noqa: E402
from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402
from langchain_core.tools import tool  # noqa: E402

from agent import chat, thumbs_down_analysis as tda  # noqa: E402
from agent.limits import tokens_this_question  # noqa: E402
from config import ANALYSIS_TOOL_CALL_LIMIT, CHAT_TOKEN_BUDGET, CHAT_TOOL_CALL_LIMIT  # noqa: E402

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))
    if not ok:
        failures.append(name)


class RepeatingModel(BaseChatModel):
    """Asks for the same tool call on every turn. `final` (tool name, args) is asked for after `repeat` calls;
    with final None it never stops by itself. Each answer reports `tokens` used."""
    tool_name: str = "search_documents"
    args: dict = {"query": "review frequency"}
    repeat: int = 100
    final: tuple | None = None
    tokens: int = 1000
    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "repeating-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        name, args = (self.final if self.final and self.calls > self.repeat else (self.tool_name, self.args))
        message = AIMessage("", tool_calls=[{"name": name, "args": args, "id": f"call-{self.calls}"}],
                            usage_metadata={"input_tokens": self.tokens - 50, "output_tokens": 50,
                                            "total_tokens": self.tokens})
        return ChatResult(generations=[ChatGeneration(message=message)])


ran = []  # every stand-in tool run


def stand_in(name: str):
    @tool(name)
    def _tool(query: str = "") -> str:
        """A stand-in search."""
        ran.append(name)
        return f"{name}: nothing new for {query!r}"
    return _tool


def run(model, tools, middleware, **kwargs) -> dict:
    agent = create_agent(model=model, tools=tools, middleware=middleware, **kwargs)
    return agent.invoke({"messages": [HumanMessage("How often is the policy reviewed?")]})


# 1. The chat: a model that searches forever
chat_tools = [stand_in(t.name) for t in chat.TOOLS]
model = RepeatingModel(tokens=1000)
ran.clear()
result = run(model, chat_tools, chat.chat_middleware(model))
check(f"chat: at most {CHAT_TOOL_CALL_LIMIT} tool calls run per question", len(ran) == CHAT_TOOL_CALL_LIMIT,
      f"{len(ran)} run, {model.calls} LLM calls")
blocked = [m for m in result["messages"] if isinstance(m, ToolMessage) and "limit" in str(m.content).lower()]
check("chat: the calls over the limit are answered with a 'limit' message, not run", len(blocked) >= 1,
      f"{len(blocked)} blocked")
check("chat: the question still ends with an assistant message", isinstance(result["messages"][-1], AIMessage))
check("chat: the LLM-call cap (8) still applies", model.calls <= 8, f"{model.calls} calls")

# 2. The chat's token budget: each call reports 12k tokens, so the 3rd call takes it past 30k
big = RepeatingModel(tokens=12_000)
result = run(big, chat_tools, chat.chat_middleware(big))
used = tokens_this_question(result["messages"])
expected_calls = -(-CHAT_TOKEN_BUDGET // 12_000)  # ceil: the call that crosses the budget is the last
check(f"token budget: stops once {CHAT_TOKEN_BUDGET} tokens are used", big.calls == expected_calls,
      f"{big.calls} LLM calls, {used} tokens")
last = result["messages"][-1]
check("token budget: ends with the budget message",
      isinstance(last, AIMessage) and last.response_metadata.get("stopped") == "token_budget", str(last.content)[:60])

# 3. The token count is per question: earlier turns don't count
history = [HumanMessage("q1"), AIMessage("a1", usage_metadata={"input_tokens": 9000, "output_tokens": 0,
                                                                "total_tokens": 9000}),
           HumanMessage("q2"), AIMessage("", usage_metadata={"input_tokens": 400, "output_tokens": 100,
                                                              "total_tokens": 500})]
check("token budget: counts only this question's calls", tokens_this_question(history) == 500,
      str(tokens_this_question(history)))

# 4. An empty final answer: asked for once more; still empty, a plain "ask again"
from agent.limits import EMPTY_ANSWER  # noqa: E402


class EmptyThenText(BaseChatModel):
    """Answers with nothing `empties` times, then with text."""
    empties: int = 1
    calls: int = 0
    saw_nudge: bool = False

    @property
    def _llm_type(self) -> str:
        return "empty-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.calls += 1
        self.saw_nudge = self.saw_nudge or "Answer the question now" in str(messages[-1].content)
        text = "" if self.calls <= self.empties else "Version 1.4, owned by the IT Manager."
        return ChatResult(generations=[ChatGeneration(message=AIMessage(text))])


model = EmptyThenText(empties=1)
result = run(model, chat_tools, chat.chat_middleware(model))
check("empty answer: asked once more with a nudge, and the real answer is shown",
      model.calls == 2 and model.saw_nudge and result["messages"][-1].content.startswith("Version 1.4"),
      f"{model.calls} calls")
check("empty answer: the nudge is not saved in the conversation",
      not any("Answer the question now" in str(m.content) for m in result["messages"]))
model = EmptyThenText(empties=5)
result = run(model, chat_tools, chat.chat_middleware(model))
check("empty twice: a plain 'ask again', never a blank", result["messages"][-1].content == EMPTY_ANSWER
      and model.calls == 2, f"{model.calls} calls")

# 5. The thumbs-down analysis: repeats search_playbook, then gives its final answer
answer = {"thumbs_down_justified": "yes", "root_cause": "retrieval_miss", "why_llm_answered": "x",
          "evidence": "y", "right_passage_chunk_id": None, "right_passage_was_retrieved": False,
          "recommended_fix": {"type": "no_action", "details": "z", "proposed_text": None}, "confidence": 0.5}
analysis_tools = [stand_in(t.name) for t in tda.TOOLS]
model = RepeatingModel(tool_name="search_playbook", args={"query": "review frequency"}, repeat=5,
                       final=("ThumbsDownAnalysis", answer), tokens=1000)
ran.clear()
result = run(model, analysis_tools, tda.analysis_middleware(), response_format=ToolStrategy(tda.ThumbsDownAnalysis))
check(f"analysis: a repeated tool runs at most {ANALYSIS_TOOL_CALL_LIMIT} times",
      ran.count("search_playbook") == ANALYSIS_TOOL_CALL_LIMIT, f"{ran.count('search_playbook')} runs")
check("analysis: the final ThumbsDownAnalysis still gets through", "structured_response" in result,
      type(result.get("structured_response")).__name__)

print("\nAll checks passed" if not failures else f"\n{len(failures)} check(s) FAILED: {', '.join(failures)}")
sys.exit(1 if failures else 0)
