r"""Creates the analytics views (docker/analytics.sql) and the read-only Postgres user that text-to-SQL runs
as: analytics_reader. Safe to rerun (it also resets the password from .env).

    .venv\Scripts\python scripts\setup_analytics_reader.py

The user can do exactly one thing: SELECT from the views in the analytics schema.
    - No rights on the real tables in public (runs, feedback, checkpoints, ...): the views read them with
      their owner's rights, so the user never needs them.
    - default_transaction_read_only: every transaction it starts is read-only, even if a write slipped past
      the SQL check in agent/analytics.py.
    - statement_timeout 5 s: a runaway query (a huge cross join) is stopped instead of loading the database.
Defence in depth: the SQL check is the first guard, this user is the one that can't be talked around.

Row-level security: the views are owned by analytics_owner (no login, not a superuser), and a policy on `runs`
lets that owner read only the clients named in the transaction's app.clients setting, which agent/analytics.py
run_sql sets from the signed-in user's token. See docker/analytics.sql.
"""

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from psycopg import sql  # noqa: E402

import config  # noqa: E402  (loads .env)
from storage import pg_records as records  # noqa: E402
from storage.postgres_store import get_pool  # noqa: E402

ROLE = config.ANALYTICS_READER
OWNER = "analytics_owner"  # owns the views (docker/analytics.sql)


def main() -> None:
    password = os.environ.get("ANALYTICS_READER_PASSWORD")
    if not password:
        sys.exit("Set ANALYTICS_READER_PASSWORD in .env first.")
    db = os.getenv("POSTGRES_DB", "pci_precheck")
    role = sql.Identifier(ROLE)
    with get_pool().connection() as conn:
        records._ensure_tables()  # runs.client_id and the clients table must exist before the views use them
        # The views' owner: a role that can't log in, can read the tables the views need, and is NOT a superuser.
        # A view reads its tables with its owner's rights, and a superuser (the app's user) skips row-level
        # security entirely. So with the app's user as owner, the policy in analytics.sql would never apply
        owner = sql.Identifier(OWNER)
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (OWNER,)).fetchone():
            conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(owner))
        # Only the tables the views read (in public, which every role can use). Nothing on the analytics schema
        # itself: it doesn't exist yet on a new database, and an owner doesn't need it
        conn.execute(sql.SQL("GRANT SELECT ON runs, eval_runs, clients TO {}").format(owner))
        # The views, their owner and the row-level security policy
        # prepare=False: several statements in one go (the pool prepares statements, which allows only one)
        conn.execute((ROOT / "docker" / "analytics.sql").read_text(encoding="utf-8"), prepare=False)
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (ROLE,)).fetchone()
        verb = "ALTER" if exists else "CREATE"
        # sql.Identifier / sql.Literal quote names and values safely (role DDL can't use %s parameters)
        conn.execute(sql.SQL(f"{verb} ROLE {{}} LOGIN PASSWORD {{}}").format(role, sql.Literal(password)))
        conn.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role))
        conn.execute(sql.SQL("ALTER ROLE {} SET statement_timeout = '5s'").format(role))
        conn.execute(sql.SQL("ALTER ROLE {} SET search_path = analytics").format(role))  # "check_results" works unqualified
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(db), role))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA analytics TO {}").format(role))
        conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO {}").format(role))  # views count as tables
        # Nothing in public: remove anything granted earlier (e.g. by hand), so only the views are readable
        conn.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {}").format(role))
    print(f"{'Updated' if exists else 'Created'} read-only user {ROLE}: SELECT on the analytics views only "
          f"(read-only transactions, 5 s timeout).")


if __name__ == "__main__":
    main()
