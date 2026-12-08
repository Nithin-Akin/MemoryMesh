"""Give the projection-version trigger narrow definer access.

Revision ID: d13f9e71a4b6
Revises: c7f3a14e9b62
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d13f9e71a4b6"
down_revision: str | Sequence[str] | None = "c7f3a14e9b62"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNER = "memorymesh_projection_guard"
_OWNER_COMMENT = "MemoryMesh immutable projection version guard owner"


def upgrade() -> None:
    op.execute(
        f"""
        DO $role$
        DECLARE
            owner_oid oid;
            owner_comment text;
        BEGIN
            SELECT oid, shobj_description(oid, 'pg_authid')
              INTO owner_oid, owner_comment
              FROM pg_catalog.pg_roles
             WHERE rolname = '{_OWNER}';

            IF owner_oid IS NULL THEN
                CREATE ROLE {_OWNER}
                    NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
                COMMENT ON ROLE {_OWNER} IS '{_OWNER_COMMENT}';
                SELECT oid INTO owner_oid FROM pg_catalog.pg_roles
                 WHERE rolname = '{_OWNER}';
            ELSIF owner_comment IS DISTINCT FROM '{_OWNER_COMMENT}' THEN
                RAISE EXCEPTION 'role name reserved for another principal';
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles
                 WHERE oid = owner_oid
                   AND (rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole
                        OR rolinherit)
            ) THEN
                RAISE EXCEPTION 'projection guard owner role has unsafe attributes';
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members
                 WHERE roleid = owner_oid OR member = owner_oid
            ) THEN
                RAISE EXCEPTION 'projection guard owner must have no role memberships';
            END IF;
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_database WHERE datdba = owner_oid
            ) OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_namespace WHERE nspowner = owner_oid
            ) OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_class WHERE relowner = owner_oid
            ) OR EXISTS (
                SELECT 1 FROM pg_catalog.pg_proc WHERE proowner = owner_oid
            ) THEN
                RAISE EXCEPTION 'projection guard owner already owns unrelated objects';
            END IF;
        END
        $role$
        """
    )
    op.execute(f"GRANT USAGE ON SCHEMA public TO {_OWNER}")
    op.execute(
        f"GRANT SELECT (tenant_id, status, baseline_revision) "
        f"ON public.tenant_history_cutovers TO {_OWNER}"
    )
    op.execute(
        f"GRANT SELECT (tenant_id, revision) "
        f"ON public.tenant_history_clocks TO {_OWNER}"
    )
    # The guard compares event.xmin with the current transaction ID. PostgreSQL
    # requires table-level SELECT for this system column, but the no-login role
    # can only run as the internal trigger definer and exposes no query results.
    op.execute(f"GRANT SELECT ON public.tenant_history_events TO {_OWNER}")
    op.execute(
        f"GRANT SELECT (tenant_id, claim_id, system_revision_from, system_revision_to) "
        f"ON public.claim_versions TO {_OWNER}"
    )
    op.execute(
        f"GRANT SELECT (tenant_id, conflict_case_id, system_revision_from, system_revision_to) "
        f"ON public.conflict_case_versions TO {_OWNER}"
    )
    op.execute(
        f"GRANT SELECT (tenant_id, decision_id, system_revision_from, system_revision_to) "
        f"ON public.memory_decision_versions TO {_OWNER}"
    )
    op.execute(
        f"GRANT SELECT (tenant_id, conflict_case_version_id, conflict_case_id, claim_id) "
        f"ON public.conflict_case_version_claims TO {_OWNER}"
    )
    op.execute("GRANT CREATE ON SCHEMA public TO " + _OWNER)
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.memorymesh_require_projection_version()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            target_tenant uuid;
            aggregate_id uuid;
            allocated_revision bigint;
            baseline_revision bigint;
            gate_status text;
            has_version boolean := false;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'projection deletion is disabled after history cutover';
            END IF;
            target_tenant := (to_jsonb(NEW)->>'tenant_id')::uuid;
            SELECT gate.status, gate.baseline_revision
              INTO gate_status, baseline_revision
              FROM public.tenant_history_cutovers AS gate
             WHERE gate.tenant_id = target_tenant;
            IF NOT FOUND OR gate_status <> 'active' THEN
                RAISE EXCEPTION 'tenant history is not open for versioned writes';
            END IF;
            IF baseline_revision IS NULL THEN
                RETURN NULL;
            END IF;
            SELECT clock.revision INTO allocated_revision
              FROM public.tenant_history_clocks AS clock
             WHERE clock.tenant_id = target_tenant;
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_history_events AS event
                 WHERE event.tenant_id = target_tenant
                   AND event.revision = allocated_revision
                   AND event.xmin::text = pg_current_xact_id()::text
            ) THEN
                RAISE EXCEPTION 'versioned projection mutation requires a revision allocated in this transaction';
            END IF;
            IF TG_TABLE_NAME = 'claims' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM public.claim_versions AS version
                     WHERE version.tenant_id = target_tenant
                       AND version.claim_id = aggregate_id
                       AND version.system_revision_from = allocated_revision
                       AND version.system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'conflict_cases' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM public.conflict_case_versions AS version
                     WHERE version.tenant_id = target_tenant
                       AND version.conflict_case_id = aggregate_id
                       AND version.system_revision_from = allocated_revision
                       AND version.system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'memory_decisions' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM public.memory_decision_versions AS version
                     WHERE version.tenant_id = target_tenant
                       AND version.decision_id = aggregate_id
                       AND version.system_revision_from = allocated_revision
                       AND version.system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'conflict_case_claims' THEN
                aggregate_id := (to_jsonb(NEW)->>'conflict_case_id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM public.conflict_case_versions AS version
                    JOIN public.conflict_case_version_claims AS link
                      ON link.tenant_id = version.tenant_id
                     AND link.conflict_case_version_id = version.id
                     AND link.conflict_case_id = version.conflict_case_id
                     AND link.claim_id = (to_jsonb(NEW)->>'claim_id')::uuid
                     WHERE version.tenant_id = target_tenant
                       AND version.conflict_case_id = aggregate_id
                       AND version.system_revision_from = allocated_revision
                       AND version.system_revision_to IS NULL
                ) INTO has_version;
            END IF;
            IF NOT has_version THEN
                RAISE EXCEPTION 'projection mutation lacks its same-revision immutable version';
            END IF;
            RETURN NULL;
        END
        $function$
        """
    )
    op.execute(
        "ALTER FUNCTION public.memorymesh_require_projection_version() "
        "OWNER TO " + _OWNER
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.memorymesh_require_projection_version() "
        "FROM PUBLIC"
    )
    op.execute(
        "DO $grant$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
        "WHERE rolname = 'memorymesh_versioned_runtime') THEN "
        "GRANT EXECUTE ON FUNCTION public.memorymesh_require_projection_version() "
        "TO memorymesh_versioned_runtime; END IF; END $grant$"
    )
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {_OWNER}")


def downgrade() -> None:
    raise RuntimeError(
        "Projection guard permissions are forward-only; reverting would break "
        "restricted runtime writes."
    )
