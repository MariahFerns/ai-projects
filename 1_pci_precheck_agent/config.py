"""All settings in one place. Secrets come from .env in this folder (see .env.example).

Every other module imports what it needs from here (e.g. `from config import DOC_TOP_K, llm`), so a
setting is changed in one place only. Values that differ per machine or are secret (API keys, the
Postgres password, which embedding model to use) are read from environment variables; the rest are
plain constants.
"""

import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_groq import ChatGroq

# The project folder (where this file lives). All paths are built from it, so the project works
# wherever it is copied or whatever the folder is called.
BASE_DIR = Path(__file__).parent
# Copies the KEY=value lines of .env into os.environ (GROQ_API_KEY, POSTGRES_*, ...).
# ChatGroq below finds GROQ_API_KEY there by itself.
load_dotenv(BASE_DIR / ".env")

# ---------- Files ----------
PRECHECKS_FILE = BASE_DIR / "data" / "prechecks.yaml"  # the checks (components/catalog.py reads it)
STANDARD_DIR = BASE_DIR / "data" / "standard"  # put the PCI DSS v4.0.1 PDF here (not committed)
STANDARD_CHUNKS = BASE_DIR / "data" / "index" / "standard_chunks.jsonl"  # Docling chunks of the standard (any model)
UPLOAD_DIR = BASE_DIR / "uploads"  # copies of files uploaded in the app
SAMPLES_DIR = BASE_DIR / "samples"  # synthetic test documents + expected.json (the answer key)

# ---------- Postgres (docker-compose.yml) ----------
# Holds LangGraph checkpoints, the client memory store and the runs / feedback / corrections tables.
# Built from the same POSTGRES_* values docker-compose uses to create the database, so they always match.
# Format: postgresql://user:password@host:port/database
POSTGRES_URL = (f"postgresql://{os.getenv('POSTGRES_USER', 'pci')}:{os.getenv('POSTGRES_PASSWORD', '')}"
                f"@{os.getenv('POSTGRES_HOST', 'localhost')}:{os.getenv('POSTGRES_PORT', '5432')}"
                f"/{os.getenv('POSTGRES_DB', 'pci_precheck')}")
# The same database as a SQLAlchemy URL ("+psycopg" = use the psycopg 3 driver): LangChain's PGVector
# vector store connects through SQLAlchemy
SQLALCHEMY_URL = POSTGRES_URL.replace("postgresql://", "postgresql+psycopg://", 1)

# ---------- Review queue (Redis + RQ, agent/review_jobs.py) ----------
# The app puts each review step on a queue; worker containers run them (docker compose --profile worker).
# Redis holds only the queue: the review itself is saved in Postgres by the checkpointer.
# REVIEW_QUEUE=inline runs reviews inside the app as before (no Redis or worker needed).
REDIS_URL = os.getenv("REDIS_URL") or f"redis://:{os.getenv('REDIS_PASSWORD', '')}@localhost:6379/0"
REVIEW_QUEUE = os.getenv("REVIEW_QUEUE", "redis").lower()
REVIEW_JOB_TIMEOUT = int(os.getenv("REVIEW_JOB_TIMEOUT", "1800"))  # seconds: a review step longer than this fails
# Automatic retries of a failed step (temporary errors only: a missing or unreadable file fails at once).
# 2 retries = 3 attempts, waiting 30 s and then 120 s, so a restarting database or API has time to come back.
REVIEW_JOB_RETRIES = int(os.getenv("REVIEW_JOB_RETRIES", "2"))
REVIEW_RETRY_DELAYS = [int(s) for s in os.getenv("REVIEW_RETRY_DELAYS", "30,120").split(",") if s.strip()]

# ---------- Chunking and retrieval ----------
MAX_CHUNK_TOKENS = 256  # Docling HybridChunker limit, counted with the embedding model's tokenizer
DOC_TOP_K = 3  # document chunks given to the LLM per precheck
STANDARD_TOP_K = 2  # PCI DSS standard chunks per precheck
# Tables checked row by row (components/tables.py, table_rules.py): one small LLM call per table maps its columns.
# The largest tables of a review are mapped first; a package rarely has more than a few that matter.
MAX_TABLES_MAPPED = 8
# How the retriever picks chunks (LangChain's search_type):
#   "similarity"  the k chunks most similar to the query
#   "mmr"         Maximal Marginal Relevance: fetch the MMR_FETCH_K most similar, then pick k that are
#                 relevant but not too similar to each other (more variety, e.g. not 3 copies of one topic)
#   "hybrid"      keyword + meaning: BM25 over the review's chunks AND the vector search (HYBRID_VECTOR_SEARCH),
#                 merged by LangChain's EnsembleRetriever (Reciprocal Rank Fusion, BM25 weighted HYBRID_BM25_WEIGHT)
#   "bm25"        keyword scoring only (for comparison)
# Applies to the evidence search. The standard and the playbook always use similarity (the standard search is
# already limited to one requirement section).
# Why hybrid is the default: the terse facts a check needs (a date cell, "Version 1.3") share the query's WORDS
# but not its meaning, so the vector search ranked longer paragraphs ABOUT dates above them. Measured:
#   retrieval only, 65 checks (2026-12-04): MMR 94%, hybrid with similarity 100% (~260 ms), hybrid with MMR 98%
#   full run_samples.py (2026-12-05): verdicts 92.3% (MMR) -> 98.5% (hybrid with similarity), retrieval 95% -> 100%
DEFAULT_RETRIEVAL_SEARCH_TYPE = "hybrid"
RETRIEVAL_SEARCH_TYPE = os.getenv("RETRIEVAL_SEARCH_TYPE", DEFAULT_RETRIEVAL_SEARCH_TYPE)
MMR_FETCH_K = 20  # candidates MMR chooses from
MMR_LAMBDA = 0.5  # 1 = pure relevance (same as similarity), 0 = pure variety
HYBRID_VECTOR_SEARCH = os.getenv("HYBRID_VECTOR_SEARCH", "similarity")
HYBRID_BM25_WEIGHT = float(os.getenv("HYBRID_BM25_WEIGHT", "0.5"))
# Reranking (components/reranker.py): the vector search fetches RERANK_FETCH_K candidates, then a cross-encoder,
# the BAAI/bge-reranker-base model (278M parameters, run as ONNX through fastembed, no torch), reads the query
# together with each candidate and keeps the best k. Applies to the evidence search (prechecks, chat, MCP).
# Measured with scripts/compare_retrieval.py (45 checks, top 3): similarity 91%, MMR 93%, rerank from 10 or 20
# candidates 96%, from 5 93%. The cost grows with the candidates: about 0.6 s (5), 1.1 s (10), 4-6 s (20) per
# search on an idle CPU, up to ~13 s on a busy one; the model is ~1 GB and needs ~1 GB more memory (the MCP
# container would need 2.1 GiB, more than its 1.5 GB on Azure).
# So it's OFF by default: our evidence documents are small (a few dozen chunks per review), MMR already gets 93%
# for free, and an assessor reviews every verdict (a retrieval miss shows as "insufficient", not as a wrong pass).
# Switch it on (RERANK=on, from 10 candidates) for large evidence packages, where the right passage hides
# among many chunks.
RERANK = os.getenv("RERANK", "off").lower() == "on"
RERANKER_MODEL = "BAAI/bge-reranker-base"
RERANK_FETCH_K = 10  # candidates the reranker orders (it's too slow to score every chunk of a review)

# ---------- Embeddings ----------
# "fastembed" = base Nomic (stage 1); "st-lora" = the stage 2 fine-tuned Nomic.
# Set EMBED_BACKEND=st-lora in .env to switch the whole agent to the fine-tuned model.
EMBED_MODEL = "nomic-ai/nomic-embed-text-v1.5"
DEFAULT_EMBED_BACKEND = "fastembed"  # the release gate reads evaluations made with the defaults
EMBED_BACKEND = os.getenv("EMBED_BACKEND", DEFAULT_EMBED_BACKEND)
EMBED_DIM = 768  # length of a Nomic vector (the PGVector embedding column is vector(768))
# Vectors are stored in Postgres (pgvector) in one collection per EMBED_BACKEND (e.g. evidence_fastembed),
# so stage 2 never overwrites stage 1's. (Vectors from one model can't be compared with another's queries.)

# Stage 1 results, frozen: stage 2 compares against this file (run_samples_<backend>.json is the latest run)
STAGE1_BASELINE = BASE_DIR / "reports" / "stage1_baseline.json"

# ---------- Stage 2 (finetune/) ----------
FINETUNE_DIR = BASE_DIR / "finetune"
CORPUS_DIR = FINETUNE_DIR / "corpus"  # Gemini-written synthetic documents
GOLDEN_DIR = FINETUNE_DIR / "golden"  # train/test pairs, review sample, API cache
LORA_DIR = BASE_DIR / "models" / "nomic-pci-lora"  # adapter/ and merged/
# gemini-3.8-flash was overloaded (503) or took 14 min per call when this was built; 2.5-flash took ~7 s
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MINILM_MODEL = "sentence-transformers/all-MiniLM-L6-v2"  # reference: a common default embedder

# ---------- Workflow limits (the graph's loops and memory) ----------
MIN_CLASSIFY_CONFIDENCE = 0.6  # below this the uploader is asked to confirm the document type
MAX_CLASSIFY_ATTEMPTS = 2  # classify -> confirm -> classify loop runs at most this many times
CORRECTIONS_PER_CHECK = 5  # past assessor corrections added to a precheck's prompt
# Which corrections, when a check has more than CORRECTIONS_PER_CHECK (agent/nodes._pick_corrections):
#   "similar"  the newest one, then those whose situation is most like the evidence being judged (embeddings)
#   "recent"   the newest ones only (the behaviour before 2026-12-05)
# Why: by date alone, an older correction that fits this exact evidence is pushed out by newer, unrelated ones.
CORRECTIONS_SELECT = os.getenv("CORRECTIONS_SELECT", "similar")
CORRECTIONS_POOL = 50  # newest corrections per check loaded for the selection (and the fallback by date)
CLIENT_HISTORY_LIMIT = 5  # earlier submissions of the same organisation recalled from memory
MAX_REPORT_REVISIONS = 2  # client report: generate -> evaluate -> revise, at most this many revisions
# The client report's LLM judge (agent/report.evaluate_report). Chosen by scripts/calibrate_report_judge.py
# against 16 hand-labelled reports (2026-12-26): Qwen 16/16, kappa 1.0; GPT-OSS 120B (the writer) 14/16, kappa
# 0.75, passing an invented name and an invented requirement. A judge from another model family than the writer
# doesn't share its blind spots. Always on Groq directly (REPORT_JUDGE_PROVIDER), as the vision step is: the
# OpenRouter route is pinned for GPT-OSS. It shares Qwen's 200k daily tokens with the vision step (~3k a round).
REPORT_JUDGE_MODEL = os.getenv("REPORT_JUDGE_MODEL", "qwen/qwen3.8-27b")
REPORT_JUDGE_PROVIDER = os.getenv("REPORT_JUDGE_PROVIDER", "groq").lower()

# ---------- LLM (GPT-OSS 120B on Groq) ----------
# LLM_MODEL in .env switches every node to another Groq model, e.g. qwen/qwen3.8-27b (paid, text + images).
# run_samples.py writes a non-default model's results to their own report, so the release gate keeps reading
# the default model's (reports/model_comparison.md has the measured comparison).
DEFAULT_LLM_MODEL = "openai/gpt-oss-120b"
LLM_MODEL = os.getenv("LLM_MODEL", DEFAULT_LLM_MODEL)
# Two narrow steps run on the smaller GPT-OSS 20B (since 2026-12-17), so they don't use 120B's daily budget:
# Groq limits each model on its own (200k tokens and, since 2026-12-17, 100 requests a day on this key), and a full
# sample run on 120B alone needed more than 100 requests.
# - The table column mapping (map_tables): point at column numbers in 8 rows, and code checks every answer
#   (table_rules.check_mapping). Measured with scripts/compare_table_mapping.py: every check flagged the same
#   rows on both models (reports/table_mapping_comparison.md); 20B sometimes picks a different ID column.
# - Classification (classify_document): pick a type from the catalog's list and copy the date, version and owner.
#   A low confidence or an unknown type still goes to a person (confirm_doc_type).
# Set either to openai/gpt-oss-120b in .env to go back. They don't follow LLM_MODEL, so a comparison run with
# another LLM_MODEL changes only the checks.
SMALL_LLM_MODEL = "openai/gpt-oss-20b"
TABLE_MAP_MODEL = os.getenv("TABLE_MAP_MODEL", SMALL_LLM_MODEL)
CLASSIFY_MODEL = os.getenv("CLASSIFY_MODEL", SMALL_LLM_MODEL)
TEMPERATURE = 0  # no randomness: the same prompt gives (nearly) the same answer, so runs are comparable
# GPT-OSS reasons before answering, so leave room. 2000 was enough until each check also wrote its found values
# (2026-12-24): answers grew from ~800 to ~1300 tokens at the 95th percentile, and on 2026-12-26 two calls were
# cut off (1815 of 2000 tokens spent reasoning). A ceiling only: an answer costs what it writes.
MAX_TOKENS = 4000
MAX_PARALLEL_CHECKS = 2  # prechecks run at the same time; Groq's free tier allows 8,000 tokens a minute

# Which route the LLM calls take (get_llm below):
#   "groq"        straight to Groq with GROQ_API_KEY (the default)
#   "openrouter"  through OpenRouter (an API that forwards to many hosts) with OPENROUTER_API_KEY, PINNED to one host,
#                 OPENROUTER_PROVIDER = Groq by default, with fallbacks off
# Why the pin: OpenRouter would otherwise send GPT-OSS to whichever host is free, and hosts serve the same open model
# differently (quantisation, reasoning defaults, how tool calls are parsed), which can change verdicts. Pinned to
# Groq it's the same model on the same hardware, so the results stay comparable with every earlier run, but the
# calls count against OpenRouter's account at Groq, not against our key's 100 requests a day.
# Only the calls made through get_llm move: the vision step (components/vision.py) and Prompt Guard stay on Groq.
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "groq").lower()
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_PROVIDER = os.getenv("OPENROUTER_PROVIDER", "groq").lower()
# The host that actually runs the model; recorded with each evaluation run (the release gate counts Groq-hosted runs)
LLM_HOST = OPENROUTER_PROVIDER if LLM_PROVIDER == "openrouter" else "groq"

# ---------- Vision step (components/vision.py) ----------
# After OCR has read an image and the guardrails have passed it, a vision model looks at the picture itself,
# for what OCR can't see: a handwritten signature, a greyed-out (disabled) rule, a ticked box, a highlighted row.
# It also reads the text again, so disagreements with OCR (999 read as 666) are shown to the assessor.
# Its findings are context, never quotable evidence: the quote check still needs the OCR text.
# Paid (Qwen 3.8 27B on Groq: $0.80 / $4.00 per million input / output tokens); a picture is ~1-3k tokens.
VISION = os.getenv("VISION", "on").lower() == "on"
VISION_MODEL = os.getenv("VISION_MODEL", "qwen/qwen3.8-27b")
# Groq takes base64 images up to 4 MB; base64 adds a third, so pictures are shrunk to stay under 2.5 MB
VISION_MAX_BYTES = 2_500_000
VISION_MAX_SIDE = 2000  # pixels: larger photos are scaled down first (text stays readable at this size)

# One shared LLM client for every node. max_retries=2 covers short network errors;
# nodes.ask_structured waits as long as Groq asks on a rate limit, then retries.
# Created on first use, not at import: `from config import llm` calls __getattr__ below (Python's
# module-level __getattr__, PEP 562). So services that never call an LLM (the MCP server container) can
# import config without GROQ_API_KEY, and least privilege holds: they aren't given the key at all.
_llm = None
_other_llms: dict = {}  # one client per other model (TABLE_MAP_MODEL, CLASSIFY_MODEL)


def _chat_model(model: str, provider: str | None = None):
    """A chat client for `model` on the LLM_PROVIDER route (or `provider`), with the shared settings."""
    provider = provider or LLM_PROVIDER
    if provider == "groq":
        return ChatGroq(model=model, temperature=TEMPERATURE, max_tokens=MAX_TOKENS, max_retries=2)
    if provider == "openrouter":
        # OpenRouter speaks the OpenAI API, so LangChain's ChatOpenAI works with its address. Imported here: only
        # this route needs langchain-openai. Its model ids for GPT-OSS are the same as Groq's (openai/gpt-oss-120b),
        # so the model settings, the llm_prices rows and the report names don't change.
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(model=model, temperature=TEMPERATURE, max_tokens=MAX_TOKENS, max_retries=2,
                          base_url=OPENROUTER_BASE_URL, api_key=os.getenv("OPENROUTER_API_KEY"),
                          # OpenRouter's provider routing: only this host, never another one, and only if it
                          # supports every parameter we send (tool calls, temperature, max tokens)
                          extra_body={"provider": {"order": [OPENROUTER_PROVIDER], "allow_fallbacks": False,
                                                   "require_parameters": True}})
    raise ValueError(f"LLM_PROVIDER must be 'groq' or 'openrouter', not {provider!r}")


def get_llm(model: str | None = None, provider: str | None = None):
    """The shared client for LLM_MODEL, or a cached one for another model (same settings; the LLM_PROVIDER route
    unless `provider` names another, as the report judge does)."""
    global _llm
    if (model is None or model == LLM_MODEL) and provider in (None, LLM_PROVIDER):
        if _llm is None:
            _llm = _chat_model(LLM_MODEL)
        return _llm
    key = (model or LLM_MODEL, provider or LLM_PROVIDER)
    if key not in _other_llms:
        _other_llms[key] = _chat_model(*key)
    return _other_llms[key]


def __getattr__(name: str):
    if name == "llm":
        return get_llm()
    raise AttributeError(f"module 'config' has no attribute {name!r}")

# ---------- Guardrails (components/guardrails.py) ----------
# Uploaded evidence and chat messages are untrusted text. Prompt injection is caught by code patterns plus
# Llama Prompt Guard 2 (a small classifier served by Groq: a score from 0 to 1 that the text tries to give
# instructions). PROMPT_GUARD=off keeps only the patterns (no Groq calls), e.g. in CI.
PROMPT_GUARD = os.getenv("PROMPT_GUARD", "on").lower() == "on"
PROMPT_GUARD_MODEL = "meta-llama/llama-prompt-guard-2-86m"
PROMPT_GUARD_THRESHOLD = 0.5  # score at or above this = suspicious
PII_SPACY_MODEL = "en_core_web_sm"  # Presidio's language model (small; the default large one is ~500 MB)

# ---------- Chat (agent/chat.py) ----------
CHAT_SEARCH_K = 4  # chunks returned by the chat's document / standard search tools
CHAT_SUMMARY_TRIGGER_TOKENS = 6000  # summarise older chat turns once the history passes this size
CHAT_KEEP_MESSAGES = 6  # the most recent messages are always kept word for word
# What one question may cost (agent/limits.py): tool calls per question, and tokens per question (the sum
# of each LLM call's input + output). A chat call is ~2-4k tokens, so 30k is well above a normal answer.
CHAT_TOOL_CALL_LIMIT = int(os.getenv("CHAT_TOOL_CALL_LIMIT", "6"))
CHAT_TOKEN_BUDGET = int(os.getenv("CHAT_TOKEN_BUDGET", "30000"))
ANALYSIS_TOOL_CALL_LIMIT = int(os.getenv("ANALYSIS_TOOL_CALL_LIMIT", "3"))  # per tool, per thumbs-down
ANALYSIS_TOKEN_BUDGET = int(os.getenv("ANALYSIS_TOKEN_BUDGET", "50000"))

# ---------- Jira (components/jira.py): tickets for approved thumbs-down fixes ----------
# A Jira Cloud site and an API token (id.atlassian.com -> Security -> API tokens) for a test project.
# Without them the ticket tool runs as a dry run: it returns the ticket it WOULD create.
JIRA_URL = os.getenv("JIRA_URL", "").rstrip("/")  # e.g. https://your-site.atlassian.net
JIRA_EMAIL = os.getenv("JIRA_EMAIL", "")
JIRA_API_TOKEN = os.getenv("JIRA_API_TOKEN", "")
JIRA_PROJECT_KEY = os.getenv("JIRA_PROJECT_KEY", "")  # e.g. PCI
JIRA_ISSUE_TYPE = os.getenv("JIRA_ISSUE_TYPE", "Task")

# ---------- Analytics (agent/analytics.py): text-to-SQL over read-only views ----------
ANALYTICS_READER = "analytics_reader"  # Postgres user that can only SELECT from the analytics views
ANALYTICS_MAX_ROWS = 500  # LIMIT added to every query that has none

# ---------- Tracing (Langfuse, components/tracing.py) ----------
# Keys and server come from .env. The Langfuse SDK reads these same variables itself; they're read here
# too so tracing can be switched off cleanly when they're missing (the agent then runs untraced).
LANGFUSE_PUBLIC_KEY = os.getenv("LANGFUSE_PUBLIC_KEY")
LANGFUSE_SECRET_KEY = os.getenv("LANGFUSE_SECRET_KEY")
LANGFUSE_BASE_URL = os.getenv("LANGFUSE_BASE_URL")  # e.g. https://cloud.langfuse.com or a self-hosted server
TRACING_ENABLED = bool(LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY) and \
    os.getenv("LANGFUSE_TRACING_ENABLED", "true").lower() != "false"
