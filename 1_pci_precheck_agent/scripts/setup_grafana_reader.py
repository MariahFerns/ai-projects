r"""Creates (or updates) the read-only Postgres user Grafana connects with: grafana_reader, SELECT only.

Production practice: a dashboard tool never gets the application's own (read-write) database user.
Run once after `docker compose up -d` (safe to rerun; it also resets the password from .env):
    .venv\Scripts\python scripts\setup_grafana_reader.py
"""

import os
import sys
from pathlib import Path

# Make the project folder importable (scripts live in scripts/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from psycopg import sql  # noqa: E402

import config  # noqa: E402,F401  (loads .env)
from storage.postgres_store import get_pool  # noqa: E402

ROLE = "grafana_reader"


def main() -> None:
    password = os.environ.get("GRAFANA_READER_PASSWORD")
    if not password:
        sys.exit("Set GRAFANA_READER_PASSWORD in .env first.")
    db = os.getenv("POSTGRES_DB", "pci_precheck")
    with get_pool().connection() as conn:
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        # sql.Identifier / sql.Literal quote names and values safely (role DDL can't use %s parameters)
        verb = "ALTER" if exists else "CREATE"
        conn.execute(sql.SQL(f"{verb} ROLE {{}} LOGIN PASSWORD {{}}").format(sql.Identifier(ROLE), sql.Literal(password)))
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), sql.Identifier(ROLE)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(ROLE)))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(sql.Identifier(ROLE)))
        # Tables created later (e.g. by a new feature) are readable too
        conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(sql.Identifier(ROLE)))
        # runs has row-level security for analytics (docker/analytics.sql): without a policy of its own this user
        # would see no reviews at all. Grafana is the staff's internal dashboard, so it sees every row, on purpose.
        # The same policy is in analytics.sql; it's repeated here in case this script runs after that one
        conn.execute("DROP POLICY IF EXISTS grafana_all ON runs")
        conn.execute(sql.SQL("CREATE POLICY grafana_all ON runs FOR SELECT TO {} USING (true)").format(sql.Identifier(ROLE)))
    print(f"{'Updated' if exists else 'Created'} read-only user {ROLE} (SELECT on all tables in {db}).")


if __name__ == "__main__":
    main()
