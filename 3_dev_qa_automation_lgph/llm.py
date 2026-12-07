from __future__ import annotations

from pathlib import Path

import config

PROMPTS_DIR = Path(__file__).parent / "prompts"


def get_llm():
    from langchain_groq import ChatGroq

    if not config.GROQ_API_KEY:
        raise RuntimeError("GROQ_API_KEY is not set (see .env.example)")
    return ChatGroq(model=config.GROQ_MODEL, temperature=config.LLM_TEMPERATURE, api_key=config.GROQ_API_KEY)


def render_prompt(name: str, **values: str) -> str:
    """Fill {{placeholders}} in prompts/<name>.md. Plain replace, so code braces in prompts are safe."""
    text = (PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value or "")
    return text


def revision_block(previous: str, feedback: str) -> str:
    """Extra prompt section used when a reviewer rejected the previous output."""
    if not feedback:
        return ""
    return (
        "\n## Reviewer feedback on your previous output\n"
        "The human reviewer REJECTED your previous output. Revise it to address every point below.\n\n"
        f"Feedback:\n{feedback}\n\nPrevious output:\n{previous}\n"
    )
