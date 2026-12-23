from __future__ import annotations

import config


def save_output(jira_key: str, filename: str, text: str) -> str:
    path = config.OUTPUTS_DIR / jira_key / filename
    path.parent.mkdir(parents=True, exist_ok=True)  # filename may have a folder in it ("scripts/...")
    path.write_text(text, encoding="utf-8")
    return str(path)


def sources_summary(hits: list[dict]) -> list[dict]:
    """What the reviewer sees under 'retrieved context' — source + score + a short preview."""
    return [{"collection": h["collection"], "source": h["source"], "score": h["score"], "preview": h["text"][:300]}
            for h in hits]


def test_cases_to_markdown(cases: list[dict]) -> str:
    out = []
    for c in cases:
        out.append(
            f"### {c['id']}: {c['title']}\n"
            f"- Priority: {c.get('priority', '')} | Type: {c.get('type', '')} | Covers: {c.get('traceability', '')}\n"
            f"- Preconditions:\n{c.get('preconditions', '')}\n"
            f"- Steps:\n{c['steps']}\n"
            f"- Expected: {c['expected']}\n"
        )
    return "\n".join(out)
