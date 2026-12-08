"""Allow the restricted runtime to take the historical cutover read lock.

Revision ID: 6ad0f4e2c817
Revises: 23d91ab8ef40
"""

from alembic import op

revision = "6ad0f4e2c817"
down_revision = "23d91ab8ef40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION public.memorymesh_lock_history_cutover_for_read(p_tenant_id uuid)
        RETURNS text
        LANGUAGE sql
        VOLATILE
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
            SELECT gate.status
            FROM public.tenant_history_cutovers AS gate
            WHERE gate.tenant_id = p_tenant_id
            FOR SHARE
        $function$
        """
    )
    op.execute(
        """REVOKE ALL ON FUNCTION
        public.memorymesh_lock_history_cutover_for_read(uuid) FROM PUBLIC"""
    )
    op.execute(
        """
        DO $grant$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles
                WHERE rolname = 'memorymesh_versioned_runtime'
            ) THEN
                GRANT EXECUTE ON FUNCTION
                    public.memorymesh_lock_history_cutover_for_read(uuid)
                    TO memorymesh_versioned_runtime;
            END IF;
        END
        $grant$
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION public.memorymesh_lock_history_cutover_for_read(uuid)"
    )
