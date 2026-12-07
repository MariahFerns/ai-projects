"""Agent 1 – Spike analysis: JIRA feature + wiki/Confluence background + dev code -> spike markdown."""

from __future__ import annotations

from agents.common import save_output, sources_summary
from llm import get_llm, render_prompt, revision_block
from rag.retriever import format_context, retrieve
from state import PipelineState
from tools.jira_client import feature_to_text, get_feature


def spike_agent(state: PipelineState) -> dict:
    key = state["jira_key"]
    feature = state.get("feature") or get_feature(key)
    feature_text = feature_to_text(feature)

    query = f"{feature.get('summary', '')}\n{feature.get('description', '')[:1000]}"
    wiki_hits = retrieve("wiki", query)
    code_hits = retrieve("dev_code", query)

    prompt = render_prompt(
        "spike",
        feature=feature_text,
        wiki_context=format_context(wiki_hits),
        code_context=format_context(code_hits),
        revision=revision_block(state.get("spike", ""), state.get("feedback", "")),
    )
    spike = get_llm().invoke(prompt).content
    save_output(key, "spike.md", spike)
    return {
        "feature": feature,
        "spike": spike,
        "sources": {**state.get("sources", {}), "spike": sources_summary(wiki_hits + code_hits)},
    }
