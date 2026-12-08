"""Allow narrowly validated closure of immutable history versions.

Revision ID: 91b5c7e2a640
Revises: f7a92c4d1e60
"""

from collections.abc import Sequence

from alembic import op

revision: str = "91b5c7e2a640"
down_revision: str | Sequence[str] | None = "f7a92c4d1e60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OWNER = "memorymesh_projection_guard"
_TABLES = (
    "claim_versions",
    "conflict_case_versions",
    "memory_decision_versions",
    "entity_alias_versions",
)


def upgrade() -> None:
    # Only this no-login trigger/function owner receives boundary UPDATE access.
    # Application roles retain no UPDATE privilege on history tables.
    for table in _TABLES:
        op.execute(
            f"GRANT SELECT (id, tenant_id, system_revision_from, "
            f"system_revision_to, system_valid_from), "
            f"UPDATE (system_valid_to, system_revision_to) "
            f"ON TABLE public.{table} TO {_OWNER}"
        )

    op.execute(f"GRANT CREATE ON SCHEMA public TO {_OWNER}")

    op.execute(
        f"""
        CREATE FUNCTION public.memorymesh_close_history_version(
            p_version_kind text,
            p_tenant_id uuid,
            p_version_id uuid,
            p_revision bigint,
            p_system_timestamp timestamptz
        ) RETURNS void
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            target_table text;
            affected_rows integer;
        BEGIN
            CASE p_version_kind
                WHEN 'claim' THEN target_table := 'claim_versions';
                WHEN 'conflict' THEN target_table := 'conflict_case_versions';
                WHEN 'decision' THEN target_table := 'memory_decision_versions';
                WHEN 'entity_alias' THEN target_table := 'entity_alias_versions';
                ELSE
                    RAISE EXCEPTION USING
                        ERRCODE = '22023',
                        MESSAGE = 'unsupported history version kind';
            END CASE;

            IF p_tenant_id IS NULL OR p_version_id IS NULL
               OR p_revision IS NULL OR p_revision <= 0
               OR p_system_timestamp IS NULL THEN
                RAISE EXCEPTION USING
                    ERRCODE = '22023',
                    MESSAGE = 'invalid history version boundary';
            END IF;

            -- The target revision must be an event allocated by this exact
            -- transaction, for this tenant and logical timestamp.
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_history_events AS event
                 WHERE event.tenant_id = p_tenant_id
                   AND event.revision = p_revision
                   AND event.system_timestamp = p_system_timestamp
                   AND event.xmin::text = pg_current_xact_id()::text
            ) THEN
                RAISE EXCEPTION USING
                    ERRCODE = '42501',
                    MESSAGE = 'history version closure requires this transaction tenant revision';
            END IF;

            EXECUTE format(
                'UPDATE public.%I '
                'SET system_valid_to = $1, system_revision_to = $2 '
                'WHERE tenant_id = $3 AND id = $4 '
                'AND system_revision_to IS NULL '
                'AND (system_valid_from, system_revision_from) < ($1, $2)',
                target_table
            ) USING p_system_timestamp, p_revision, p_tenant_id, p_version_id;
            GET DIAGNOSTICS affected_rows = ROW_COUNT;
            IF affected_rows <> 1 THEN
                -- Same response for absent, foreign-tenant, already-closed,
                -- and non-current rows avoids exposing cross-tenant existence.
                RAISE EXCEPTION USING
                    ERRCODE = '42501',
                    MESSAGE = 'no closable current history version in tenant';
            END IF;
        END
        $function$
        """
    )
    op.execute(
        "ALTER FUNCTION public.memorymesh_close_history_version("
        "text, uuid, uuid, bigint, timestamptz) OWNER TO " + _OWNER
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.memorymesh_close_history_version("
        "text, uuid, uuid, bigint, timestamptz) FROM PUBLIC"
    )
    op.execute(
        "DO $grant$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
        "WHERE rolname = 'memorymesh_versioned_runtime') THEN "
        "GRANT EXECUTE ON FUNCTION public.memorymesh_close_history_version("
        "text, uuid, uuid, bigint, timestamptz) "
        "TO memorymesh_versioned_runtime; END IF; "
        "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
        "WHERE rolname = 'memorymesh_runtime') THEN "
        "GRANT EXECUTE ON FUNCTION public.memorymesh_close_history_version("
        "text, uuid, uuid, bigint, timestamptz) "
        "TO memorymesh_runtime; END IF; END $grant$"
    )
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {_OWNER}")


def downgrade() -> None:
    raise RuntimeError(
        "History version closure is required for restricted runtime writes and "
        "cannot be safely removed by downgrade."
    )
