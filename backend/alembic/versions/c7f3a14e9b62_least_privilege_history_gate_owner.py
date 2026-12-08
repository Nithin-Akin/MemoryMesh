"""Move the history gate helper to a dedicated least-privilege owner.

Revision ID: c7f3a14e9b62
Revises: 8e74d2c6a913
"""

import sqlalchemy as sa

from alembic import op

revision = "c7f3a14e9b62"
down_revision = "8e74d2c6a913"
branch_labels = None
depends_on = None

_OWNER = "memorymesh_history_gate_owner"
_OWNER_COMMENT = "MemoryMesh history cutover lock function owner"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index(
        "ix_claim_versions_subject_text_trgm",
        "claim_versions",
        ["subject_text"],
        postgresql_using="gin",
        postgresql_ops={"subject_text": "gin_trgm_ops"},
        postgresql_where=sa.text("subject_text IS NOT NULL"),
    )
    op.create_index(
        "ix_claim_versions_object_text_trgm",
        "claim_versions",
        ["object_text"],
        postgresql_using="gin",
        postgresql_ops={"object_text": "gin_trgm_ops"},
        postgresql_where=sa.text("object_text IS NOT NULL"),
    )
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
                RAISE EXCEPTION 'history gate owner role has unsafe attributes';
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members
                 WHERE roleid = owner_oid OR member = owner_oid
            ) THEN
                RAISE EXCEPTION 'history gate owner must have no role memberships';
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
                RAISE EXCEPTION 'history gate owner already owns unrelated objects';
            END IF;
        END
        $role$
        """
    )
    op.execute(
        f"GRANT USAGE ON SCHEMA public TO {_OWNER}"
    )
    op.execute(
        f"GRANT SELECT (tenant_id, status), UPDATE (status) "
        f"ON TABLE public.tenant_history_cutovers TO {_OWNER}"
    )
    # PostgreSQL requires UPDATE privilege on at least one column for SELECT
    # FOR SHARE. CREATE is needed only for ALTER FUNCTION OWNER and is removed
    # immediately afterwards.
    op.execute(f"GRANT CREATE ON SCHEMA public TO {_OWNER}")
    op.execute(
        "ALTER FUNCTION public.memorymesh_lock_history_cutover_for_read(uuid) "
        "SET search_path = pg_catalog"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION "
        "public.memorymesh_lock_history_cutover_for_read(uuid) FROM PUBLIC"
    )
    op.execute(
        "DO $revoke$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
        "WHERE rolname = 'memorymesh_versioned_runtime') THEN "
        "REVOKE SELECT ON TABLE public.tenant_history_cutovers "
        "FROM memorymesh_versioned_runtime; END IF; END $revoke$"
    )
    op.execute(
        """
        DO $grant$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles
                       WHERE rolname = 'memorymesh_versioned_runtime') THEN
                GRANT EXECUTE ON FUNCTION
                    public.memorymesh_lock_history_cutover_for_read(uuid)
                    TO memorymesh_versioned_runtime;
            END IF;
        END
        $grant$
        """
    )
    op.execute(
        "ALTER FUNCTION public.memorymesh_lock_history_cutover_for_read(uuid) "
        f"OWNER TO {_OWNER}"
    )
    op.execute(f"REVOKE CREATE ON SCHEMA public FROM {_OWNER}")


def downgrade() -> None:
    op.execute(
        "ALTER FUNCTION public.memorymesh_lock_history_cutover_for_read(uuid) "
        "OWNER TO CURRENT_USER"
    )
    op.execute(
        f"REVOKE ALL ON TABLE public.tenant_history_cutovers FROM {_OWNER}"
    )
    op.execute(
        "DO $grant$ BEGIN "
        "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
        "WHERE rolname = 'memorymesh_versioned_runtime') THEN "
        "GRANT SELECT ON TABLE public.tenant_history_cutovers "
        "TO memorymesh_versioned_runtime; END IF; END $grant$"
    )
    op.execute(f"REVOKE USAGE, CREATE ON SCHEMA public FROM {_OWNER}")
    op.drop_index("ix_claim_versions_object_text_trgm", table_name="claim_versions")
    op.drop_index("ix_claim_versions_subject_text_trgm", table_name="claim_versions")
