#!/bin/sh
# Runs BEFORE the snapshot is loaded (docker-entrypoint-initdb.d runs files in name order: this, then
# snapshot.sql.gz, then zz_readers.sh). pg_dump never copies roles, but the snapshot has row-level security
# policies on runs that name two of them (docker/analytics.sql, scripts/setup_grafana_reader.py): without these
# roles the snapshot fails to load. Neither can log in yet; zz_readers.sh finishes them.
set -e
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" <<'SQL'
CREATE ROLE analytics_owner NOLOGIN NOSUPERUSER NOBYPASSRLS;
CREATE ROLE grafana_reader NOLOGIN;
SQL
