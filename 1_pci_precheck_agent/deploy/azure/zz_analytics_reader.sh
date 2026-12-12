#!/bin/sh
# Runs after the snapshot is loaded (docker-entrypoint-initdb.d runs files in name order: snapshot.sql.gz,
# then this). pg_dump copies tables and views but never users, so the read-only analytics_reader user that
# run_analytics_sql connects as is created here, with the same limits as scripts/setup_analytics_reader.py.
set -e
# The snapshot is made with --no-owner, so the views now belong to the database's superuser, which skips
# row-level security. Give them back to analytics_owner (created by 00_roles.sh), as scripts/setup_analytics_reader.py does
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
GRANT USAGE ON SCHEMA analytics TO analytics_owner;
GRANT SELECT ON runs, eval_runs, clients TO analytics_owner;
ALTER VIEW analytics.reviews OWNER TO analytics_owner;
ALTER VIEW analytics.check_results OWNER TO analytics_owner;
ALTER VIEW analytics.eval_runs OWNER TO analytics_owner;
SQL
if [ -z "$ANALYTICS_READER_PASSWORD" ]; then
    echo "ANALYTICS_READER_PASSWORD not set: skipping analytics_reader (run_analytics_sql won't work)"
    exit 0
fi
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$ANALYTICS_READER_PASSWORD" <<'SQL'
CREATE ROLE analytics_reader LOGIN PASSWORD :'pw';
ALTER ROLE analytics_reader SET default_transaction_read_only = on;
ALTER ROLE analytics_reader SET statement_timeout = '5s';
ALTER ROLE analytics_reader SET search_path = analytics;
GRANT USAGE ON SCHEMA analytics TO analytics_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO analytics_reader;
SQL
