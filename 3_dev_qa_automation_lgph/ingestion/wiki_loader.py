"""Pull MediaWiki pages (explicit list and/or a category) via the MediaWiki API and chunk them."""

from __future__ import annotations

import re

import requests

import config
from ingestion.chunker import chunk_markdown


def _api(params: dict) -> dict:
    resp = requests.get(config.WIKI_API_URL, params={**params, "format": "json"}, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _category_pages(category: str) -> list[str]:
    titles, cont = [], {}
    while True:
        data = _api({"action": "query", "list": "categorymembers", "cmtitle": f"Category:{category}",
                     "cmlimit": "500", **cont})
        titles += [m["title"] for m in data["query"]["categorymembers"] if m["ns"] == 0]
        if "continue" not in data:
            return titles
        cont = data["continue"]


def wikitext_to_markdown(text: str) -> str:
    """Good-enough conversion: headings, links, bold/italic, templates and refs stripped."""
    text = re.sub(r"^(={2,6})\s*(.*?)\s*\1\s*$", lambda m: "#" * (len(m.group(1)) - 1) + " " + m.group(2),
                  text, flags=re.MULTILINE)
    text = re.sub(r"<ref[^>]*?/>|<ref[^>]*>.*?</ref>", "", text, flags=re.DOTALL)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s+([^\]]+)\]", r"\1", text)
    text = text.replace("'''", "**").replace("''", "*")
    return text


def load_wiki() -> list[dict]:
    if not config.WIKI_API_URL:
        print("MediaWiki: WIKI_API_URL not set, skipping")
        return []
    titles = list(config.WIKI_PAGES)
    if config.WIKI_CATEGORY:
        titles += _category_pages(config.WIKI_CATEGORY)
    chunks = []
    for title in dict.fromkeys(titles):
        data = _api({"action": "parse", "page": title, "prop": "wikitext", "redirects": 1})
        if "error" in data:
            print(f"  wiki page {title!r}: {data['error'].get('info')}")
            continue
        md = f"# {title}\n\n" + wikitext_to_markdown(data["parse"]["wikitext"]["*"])
        chunks += chunk_markdown(md, source=f"wiki:{title}")
    print(f"MediaWiki: {len(titles)} pages, {len(chunks)} chunks")
    return chunks
