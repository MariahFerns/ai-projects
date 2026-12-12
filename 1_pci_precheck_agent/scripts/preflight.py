r"""Preflight: is everything in place to run reviews? One line per item, ✅ or ❌ with how to fix it.

    .venv\Scripts\python scripts\preflight.py

Run it after setting up a machine, before a demo, or when something fails in a way that isn't obvious.
No LLM calls and no changes: it only looks. Exit code 1 if anything required is missing (⚠ = optional).
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

missing = []


def line(ok: bool | None, what: str, fix: str = "") -> None:
    """ok: True ✅, False ❌ (required), None ⚠ (optional)."""
    mark = {True: "✅", False: "❌", None: "⚠ "}[ok]
    print(f"{mark} {what}" + (f"  ->  {fix}" if fix and not ok else ""))
    if ok is False:
        missing.append(what)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    from config import BASE_DIR, EMBED_BACKEND, REVIEW_QUEUE, SAMPLES_DIR

    print("Settings (.env)")
    for key in ("GROQ_API_KEY", "POSTGRES_PASSWORD"):
        line(bool(os.getenv(key)), key, f"set {key} in .env (see .env.example)")
    if REVIEW_QUEUE != "inline":
        line(bool(os.getenv("REDIS_PASSWORD")), "REDIS_PASSWORD", "set it in .env")
    for key, why in (("LANGFUSE_PUBLIC_KEY", "tracing"), ("ANALYTICS_READER_PASSWORD", "the analytics page"),
                     ("GRAFANA_READER_PASSWORD", "Grafana dashboards")):
        line(True if os.getenv(key) else None, f"{key} ({why})", "optional")

    print("\nServices")
    try:
        from storage import pg_records as records
        records._execute("SELECT 1")
        line(True, "Postgres reachable")
        ext = records._execute("SELECT extversion FROM pg_extension WHERE extname = 'vector'")
        line(bool(ext), f"pgvector extension{' ' + ext[0]['extversion'] if ext else ''}", "docker compose up -d (image pgvector/pgvector)")
    except Exception as exc:  # noqa: BLE001
        line(False, f"Postgres reachable ({type(exc).__name__})", "start Docker Desktop, then: docker compose up -d")
        records = None
    if REVIEW_QUEUE != "inline":
        try:
            from agent.review_jobs import redis_connection
            redis_connection().ping()
            line(True, "Redis reachable")
        except Exception as exc:  # noqa: BLE001
            line(False, f"Redis reachable ({type(exc).__name__})", "docker compose up -d redis")

    print("\nData")
    if records is not None:
        counts = {r["name"]: r["n"] for r in records._execute(
            "SELECT c.name, count(e.id) AS n FROM langchain_pg_collection c "
            "LEFT JOIN langchain_pg_embedding e ON e.collection_id = c.uuid GROUP BY c.name")}
        line(counts.get(f"playbook_{EMBED_BACKEND}", 0) > 0, f"remediation playbook indexed ({counts.get(f'playbook_{EMBED_BACKEND}', 0)} entries)",
             r".venv\Scripts\python scripts\ingest_playbook.py")
        n_std = counts.get(f"standard_{EMBED_BACKEND}", 0)
        line(True if n_std else None, f"PCI DSS standard indexed ({n_std} chunks)",
             r"optional: PDF in data\standard\, then scripts\ingest_standard.py")
        try:
            from agent import analytics
            analytics.run_sql("SELECT count(*) FROM analytics.reviews", scope=analytics.ALL_CLIENTS)  # an admin check
            line(True, "analytics_reader can read the analytics views")
        except Exception as exc:  # noqa: BLE001
            line(None, f"analytics_reader ({type(exc).__name__})", r"optional: scripts\setup_analytics_reader.py")
    line((SAMPLES_DIR / "expected.json").exists(), "samples and their answer key", r"scripts\generate_samples.py")
    line((SAMPLES_DIR / "guardrails" / "cases.json").exists(), "guardrail test samples", r"scripts\generate_samples.py")
    router = BASE_DIR / "models" / "router.joblib"
    line(True if router.exists() else None, "trained intent router (assistant)", r"scripts\train_router.py")
    graph = BASE_DIR / "data" / "index" / "pci_graph.graphml"
    line(True if graph.exists() else None, "requirement graph (GraphRAG)", r"scripts\build_graph.py")

    print("\nAccess")
    keys = BASE_DIR / "secrets" / "mcp"
    line((keys / "public_key.pem").exists(), "token public key (sign-in, MCP)", r"scripts\mcp_tokens.py keys")
    line(True if (keys / "private_key.pem").exists() else None, "token private key (to issue tokens; only on the issuer's machine)",
         "optional here")

    print("\nModels")
    try:
        from components.guardrails import _presidio
        line(_presidio() is not None, "Presidio + spaCy model (personal data masking)",
             "pip install -r requirements.txt (includes en_core_web_sm)")
    except Exception as exc:  # noqa: BLE001
        line(False, f"Presidio ({type(exc).__name__}: {exc})", "pip install -r requirements.txt")

    print(f"\n{'Ready.' if not missing else f'{len(missing)} required item(s) missing.'}")
    sys.exit(1 if missing else 0)


if __name__ == "__main__":
    main()
