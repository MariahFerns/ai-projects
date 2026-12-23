"""Central settings, read from environment / .env."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: str = "false") -> bool:
    return os.getenv(name, default).lower() in {"1", "true", "yes", "y"}


def _list(name: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, "").split(",") if x.strip()]


# LLM (Groq)
GROQ_API_KEY = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
LLM_TEMPERATURE = float(os.getenv("LLM_TEMPERATURE", "0.1"))
# How structured answers (test cases, scripts) are requested. "json_schema": the JSON is the model's answer.
# "function_calling" (the old default) put whole Python files into tool-call arguments, and gpt-oss-120b broke
# the escaping there in 12 of 12 script calls in the evaluation.
STRUCTURED_METHOD = os.getenv("STRUCTURED_METHOD", "json_schema")
STRUCTURED_REASONING = os.getenv("STRUCTURED_REASONING", "low")  # gpt-oss only: low / medium / high

# RAG
CHROMA_DIR = Path(os.getenv("CHROMA_DIR", ROOT / "data" / "chroma"))
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "all-MiniLM-L6-v2")
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "5"))
# Each retrieved chunk is truncated to this many chars so prompts stay within Groq rate limits.
RAG_CHUNK_CHARS = int(os.getenv("RAG_CHUNK_CHARS", "1500"))

COLLECTIONS = {
    "wiki": "wiki",                    # Confluence + MediaWiki background knowledge
    "dev_code": "dev_code",            # development code (current architecture)
    "architecture": "architecture",    # system architecture docs
    "automation_repo": "automation_repo",
}

# JIRA (feature details)
JIRA_URL = os.getenv("JIRA_URL", "")
JIRA_USER = os.getenv("JIRA_USER", "")
JIRA_TOKEN = os.getenv("JIRA_TOKEN", "")
JIRA_CLOUD = _bool("JIRA_CLOUD", "true")
JIRA_AC_FIELD = os.getenv("JIRA_AC_FIELD", "")  # custom field id for acceptance criteria, e.g. customfield_10045

# Confluence
CONFLUENCE_URL = os.getenv("CONFLUENCE_URL", "")
CONFLUENCE_USER = os.getenv("CONFLUENCE_USER", JIRA_USER)
CONFLUENCE_TOKEN = os.getenv("CONFLUENCE_TOKEN", JIRA_TOKEN)
CONFLUENCE_SPACES = _list("CONFLUENCE_SPACES")
CONFLUENCE_LABEL = os.getenv("CONFLUENCE_LABEL", "")

# MediaWiki
WIKI_API_URL = os.getenv("WIKI_API_URL", "")  # e.g. https://wiki.company.com/api.php
WIKI_PAGES = _list("WIKI_PAGES")
WIKI_CATEGORY = os.getenv("WIKI_CATEGORY", "")

# Local sources
DEV_CODE_PATH = Path(os.getenv("DEV_CODE_PATH", ROOT / "sources" / "dev_code"))
ARCHITECTURE_DOCS_PATH = Path(os.getenv("ARCHITECTURE_DOCS_PATH", ROOT / "sources" / "architecture"))
AUTOMATION_REPO_PATH = Path(os.getenv("AUTOMATION_REPO_PATH", ROOT / "sources" / "automation_repo"))
AUTOMATION_REPO_URL = os.getenv("AUTOMATION_REPO_URL", "")  # cloned into AUTOMATION_REPO_PATH if missing
AUTOMATION_BASE_BRANCH = os.getenv("AUTOMATION_BASE_BRANCH", "main")
AUTOMATION_TESTS_DIR = os.getenv("AUTOMATION_TESTS_DIR", "tests")
AUTOMATION_PYTHON = os.getenv("AUTOMATION_PYTHON", "")  # python of the automation repo's venv; defaults to ours
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")

# Jenkins
JENKINS_URL = os.getenv("JENKINS_URL", "")
JENKINS_USER = os.getenv("JENKINS_USER", "")
JENKINS_TOKEN = os.getenv("JENKINS_TOKEN", "")
JENKINS_JOB = os.getenv("JENKINS_JOB", "")
JENKINS_BRANCH_PARAM = os.getenv("JENKINS_BRANCH_PARAM", "BRANCH")
JENKINS_TIMEOUT_SECONDS = int(os.getenv("JENKINS_TIMEOUT_SECONDS", "3600"))

# Pipeline
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))
OUTPUTS_DIR = ROOT / "outputs"
SAMPLES_DIR = ROOT / "samples"
CHECKPOINT_DB = ROOT / "data" / "checkpoints.sqlite"
