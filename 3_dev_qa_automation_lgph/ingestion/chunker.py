"""Section-wise Markdown chunking (adapted from ADVANCED/day5_rag/chunk_markdown.py)."""

from __future__ import annotations

import re

MAX_CHUNK_CHARS = 2500

_HEADING = re.compile(r"^(#{1,3})\s+(.*)$", re.MULTILINE)


def chunk_markdown(text: str, source: str, max_chars: int = MAX_CHUNK_CHARS) -> list[dict]:
    """Split on #/##/### headings; the heading stays with its body so each chunk carries its own context.
    Oversized sections are split further on blank lines."""
    matches = list(_HEADING.finditer(text))
    sections: list[tuple[str, str]] = []
    if not matches or matches[0].start() > 0:
        intro = text[: matches[0].start()] if matches else text
        if intro.strip():
            sections.append(("", intro.strip()))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        body = text[m.end():end].strip()
        if body:
            sections.append((m.group(2).strip(), body))

    chunks = []
    for heading, body in sections:
        for part in _split(body, max_chars):
            chunks.append({
                "id": f"{source}#{len(chunks)}",
                "source": source,
                "section": heading,
                "text": f"{heading}\n{part}" if heading else part,
            })
    return chunks


def _split(body: str, max_chars: int) -> list[str]:
    if len(body) <= max_chars:
        return [body]
    parts, current = [], ""
    for para in body.split("\n\n"):
        if current and len(current) + len(para) + 2 > max_chars:
            parts.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
        while len(current) > max_chars:  # a single huge paragraph
            parts.append(current[:max_chars])
            current = current[max_chars:]
    if current:
        parts.append(current)
    return parts
