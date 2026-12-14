#!/usr/bin/env bash
# Creates the two database roles, the development and test databases, and a local .env.
# Safe to run again: existing databases and an existing .env are left alone.
#
# Connects as a PostgreSQL superuser using the usual PG* variables. With Docker Compose:
#   PSQL="docker compose exec -T db psql -U postgres" scripts/setup-database.sh
set -euo pipefail
cd "$(dirname "$0")/.."

PSQL="${PSQL:-psql}"
run() { $PSQL -X -q -v ON_ERROR_STOP=1 -d "${1:-postgres}"; }

if [[ -f .env ]]; then
  echo ".env already exists, so roles keep their passwords and .env is unchanged."
  set_passwords=""
else
  owner_password="$(openssl rand -hex 24)"
  app_password="$(openssl rand -hex 24)"
  # Passed on standard input, so they never appear in the process list.
  set_passwords="
    ALTER ROLE vea_owner PASSWORD '${owner_password}';
    ALTER ROLE vea_app PASSWORD '${app_password}';"
fi

run <<SQL
SET log_statement = 'none';
DO \$\$ BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vea_owner') THEN CREATE ROLE vea_owner; END IF;
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'vea_app') THEN CREATE ROLE vea_app; END IF;
END \$\$;
ALTER ROLE vea_owner LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
ALTER ROLE vea_app   LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
${set_passwords}
SQL

for database in vea_dev vea_test; do
  run <<SQL
SELECT 'CREATE DATABASE ${database} OWNER vea_owner'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '${database}') \gexec
REVOKE ALL ON DATABASE ${database} FROM PUBLIC;
GRANT CONNECT ON DATABASE ${database} TO vea_app;
SQL
done

if [[ -n "$set_passwords" ]]; then
  host="localhost:${PGPORT:-5432}"
  owner="postgresql+asyncpg://vea_owner:${owner_password}@${host}"
  app="postgresql+asyncpg://vea_app:${app_password}@${host}"
  umask 077
  sed -e "s|^DATABASE_URL=.*|DATABASE_URL=${app}/vea_dev|" \
      -e "s|^MIGRATION_DATABASE_URL=.*|MIGRATION_DATABASE_URL=${owner}/vea_dev|" \
      -e "s|^TEST_DATABASE_URL=.*|TEST_DATABASE_URL=${app}/vea_test|" \
      -e "s|^TEST_MIGRATION_DATABASE_URL=.*|TEST_MIGRATION_DATABASE_URL=${owner}/vea_test|" \
      .env.example > .env
  echo "Created roles, databases and .env."
fi
echo "Next: cd backend && uv run alembic upgrade head"
