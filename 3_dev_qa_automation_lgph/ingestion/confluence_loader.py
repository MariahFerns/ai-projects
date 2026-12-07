"""Pull Confluence pages (by space, optionally filtered by label) and chunk them."""

from __future__ import annotations

import config
from ingestion.chunker import chunk_markdown


def load_confluence() -> list[dict]:
    from atlassian import Confluence
    from markdownify import markdownify

    if not (config.CONFLUENCE_URL and config.CONFLUENCE_SPACES):
        print("Confluence: CONFLUENCE_URL / CONFLUENCE_SPACES not set, skipping")
        return []

    client = Confluence(url=config.CONFLUENCE_URL, username=config.CONFLUENCE_USER,
                        password=config.CONFLUENCE_TOKEN, cloud=config.JIRA_CLOUD)
    chunks = []
    for space in config.CONFLUENCE_SPACES:
        start, limit = 0, 50
        while True:
            pages = client.get_all_pages_from_space(space, start=start, limit=limit,
                                                    expand="body.storage,metadata.labels")
            if not pages:
                break
            for page in pages:
                if config.CONFLUENCE_LABEL:
                    labels = {l["name"] for l in page.get("metadata", {}).get("labels", {}).get("results", [])}
                    if config.CONFLUENCE_LABEL not in labels:
                        continue
                html = page["body"]["storage"]["value"]
                md = f"# {page['title']}\n\n" + markdownify(html, heading_style="ATX")
                chunks += chunk_markdown(md, source=f"confluence:{space}/{page['title']}")
            start += limit
        print(f"Confluence space {space}: {len(chunks)} chunks so far")
    return chunks
