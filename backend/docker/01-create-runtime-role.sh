#!/bin/bash
set -euo pipefail

if [[ -z "${MEMORYMESH_RUNTIME_DB_PASSWORD:-}" ]]; then
  echo "MEMORYMESH_RUNTIME_DB_PASSWORD is required" >&2
  exit 1
fi
if [[ -z "${MEMORYMESH_VERSIONED_RUNTIME_DB_PASSWORD:-}" ]]; then
  echo "MEMORYMESH_VERSIONED_RUNTIME_DB_PASSWORD is required" >&2
  exit 1
fi

psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=runtime_password="$MEMORYMESH_RUNTIME_DB_PASSWORD" <<'SQL'
SELECT format(
  'CREATE ROLE memorymesh_runtime LOGIN PASSWORD %L',
  :'runtime_password'
)
WHERE NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_runtime'
) \gexec
SQL
psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=runtime_password="$MEMORYMESH_RUNTIME_DB_PASSWORD" <<'SQL'
ALTER ROLE memorymesh_runtime WITH PASSWORD :'runtime_password';
SQL
psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=versioned_runtime_password="$MEMORYMESH_VERSIONED_RUNTIME_DB_PASSWORD" <<'SQL'
SELECT format(
  'CREATE ROLE memorymesh_versioned_runtime LOGIN PASSWORD %L',
  :'versioned_runtime_password'
)
WHERE NOT EXISTS (
  SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_versioned_runtime'
) \gexec
SQL
psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 \
  --set=versioned_runtime_password="$MEMORYMESH_VERSIONED_RUNTIME_DB_PASSWORD" <<'SQL'
ALTER ROLE memorymesh_versioned_runtime WITH PASSWORD :'versioned_runtime_password';
SQL
psql \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 <<'SQL'
DO $$
DECLARE owner_name text := current_user;
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_versioned_runtime') THEN
    EXECUTE format(
      'GRANT CONNECT ON DATABASE %I TO memorymesh_versioned_runtime',
      current_database()
    );
    GRANT USAGE ON SCHEMA public TO memorymesh_versioned_runtime;
    GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public
      TO memorymesh_versioned_runtime;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public
      TO memorymesh_versioned_runtime;
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
      'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO memorymesh_versioned_runtime',
      owner_name
    );
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
      'GRANT USAGE, SELECT ON SEQUENCES TO memorymesh_versioned_runtime',
      owner_name
    );
    IF to_regclass('public.tenant_history_clocks') IS NOT NULL THEN
      REVOKE INSERT, UPDATE, DELETE ON tenant_history_clocks FROM memorymesh_versioned_runtime;
      REVOKE INSERT, UPDATE, DELETE ON tenant_history_events FROM memorymesh_versioned_runtime;
      GRANT EXECUTE ON FUNCTION memorymesh_allocate_tenant_revision(uuid, uuid, text)
        TO memorymesh_versioned_runtime;
    END IF;
    IF to_regclass('public.tenant_history_cutovers') IS NOT NULL THEN
      REVOKE INSERT, UPDATE, DELETE ON tenant_history_cutovers FROM memorymesh_versioned_runtime;
      REVOKE INSERT, UPDATE, DELETE ON tenant_history_baseline_manifest FROM memorymesh_versioned_runtime;
      GRANT SELECT ON tenant_history_cutovers TO memorymesh_versioned_runtime;
    END IF;
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_runtime') THEN
    REVOKE INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public FROM memorymesh_runtime;
    REVOKE USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public FROM memorymesh_runtime;
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
      'REVOKE INSERT, UPDATE, DELETE ON TABLES FROM memorymesh_runtime',
      owner_name
    );
    EXECUTE format(
      'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
      'REVOKE USAGE, SELECT ON SEQUENCES FROM memorymesh_runtime',
      owner_name
    );
  END IF;
END $$;
SQL
