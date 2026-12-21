#!/bin/bash
# Creates the read-only database user the checker uses to read evidence lines
# (NFR7). Runs once, when the Postgres container is first created. The password
# comes from the environment, never from the repository.
set -euo pipefail
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
     -v reader_password="${READER_PASSWORD:?READER_PASSWORD is not set}" <<'SQL'
SELECT format('CREATE ROLE logproof_reader LOGIN PASSWORD %L', :'reader_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'logproof_reader') \gexec
GRANT CONNECT ON DATABASE logproof TO logproof_reader;
GRANT USAGE ON SCHEMA public TO logproof_reader;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO logproof_reader;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO logproof_reader;
ALTER ROLE logproof_reader SET default_transaction_read_only = on;
SQL
