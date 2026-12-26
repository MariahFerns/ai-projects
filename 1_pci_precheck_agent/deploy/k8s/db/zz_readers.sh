#!/bin/sh
# Runs after the snapshot is loaded. pg_dump copies tables, views and policies but never users or grants
# (the snapshot is made with --no-owner --no-privileges), so this gives back what the setup scripts give locally:
#   analytics_owner   owns the analytics views again (a superuser owner would skip row-level security)
#   analytics_reader  the read-only user run_analytics_sql connects as  (scripts/setup_analytics_reader.py)
#   grafana_reader    the read-only user Grafana's datasource uses       (scripts/setup_grafana_reader.py)
# The passwords come from the postgres-auth secret (scripts/k8s_secrets.py); a missing one skips that user.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
GRANT SELECT ON runs, eval_runs, clients TO analytics_owner;
ALTER VIEW analytics.reviews OWNER TO analytics_owner;
ALTER VIEW analytics.check_results OWNER TO analytics_owner;
ALTER VIEW analytics.eval_runs OWNER TO analytics_owner;
SQL

if [ -n "$ANALYTICS_READER_PASSWORD" ]; then
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$ANALYTICS_READER_PASSWORD" <<'SQL'
CREATE ROLE analytics_reader LOGIN PASSWORD :'pw';
ALTER ROLE analytics_reader SET default_transaction_read_only = on;
ALTER ROLE analytics_reader SET statement_timeout = '5s';
ALTER ROLE analytics_reader SET search_path = analytics;
GRANT USAGE ON SCHEMA analytics TO analytics_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO analytics_reader;
SQL
else
    echo "ANALYTICS_READER_PASSWORD not set: skipping analytics_reader (run_analytics_sql won't work)"
fi

if [ -n "$GRAFANA_READER_PASSWORD" ]; then
    psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v pw="$GRAFANA_READER_PASSWORD" -v db="$POSTGRES_DB" <<'SQL'
ALTER ROLE grafana_reader LOGIN PASSWORD :'pw';
ALTER ROLE grafana_reader SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE :"db" TO grafana_reader;
GRANT USAGE ON SCHEMA public TO grafana_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO grafana_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO grafana_reader;
SQL
else
    echo "GRAFANA_READER_PASSWORD not set: Grafana's Postgres dashboards won't load"
fi
