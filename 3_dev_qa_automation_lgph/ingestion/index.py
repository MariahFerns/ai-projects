"""Build / refresh the Chroma collections.

    python -m ingestion.index --all
    python -m ingestion.index --wiki --dev-code --reset
"""

from __future__ import annotations

import argparse

import config
from ingestion.code_loader import chunk_code_repo
from ingestion.confluence_loader import load_confluence
from ingestion.docs_loader import load_docs
from ingestion.wiki_loader import load_wiki
from rag.retriever import add_chunks, reset_collection
from tools.git_client import ensure_automation_repo


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--wiki", action="store_true", help="Confluence + MediaWiki")
    parser.add_argument("--dev-code", action="store_true")
    parser.add_argument("--architecture", action="store_true", help="architecture docs")
    parser.add_argument("--automation", action="store_true", help="automation framework repo")
    parser.add_argument("--reset", action="store_true", help="drop the collection before indexing")
    args = parser.parse_args()

    jobs = {
        "wiki": (args.wiki, lambda: load_confluence() + load_wiki()),
        "dev_code": (args.dev_code, lambda: chunk_code_repo(config.DEV_CODE_PATH)),
        "architecture": (args.architecture, lambda: load_docs(config.ARCHITECTURE_DOCS_PATH)),
        "automation_repo": (args.automation, lambda: chunk_code_repo(ensure_automation_repo())),
    }
    if not any(selected for selected, _ in jobs.values()) and not args.all:
        parser.error("choose --all or at least one source")

    for name, (selected, load) in jobs.items():
        if not (selected or args.all):
            continue
        print(f"== {name} ==")
        chunks = load()
        if args.reset:
            reset_collection(config.COLLECTIONS[name])
        add_chunks(config.COLLECTIONS[name], chunks)
        print(f"{name}: indexed {len(chunks)} chunks")


if __name__ == "__main__":
    main()
