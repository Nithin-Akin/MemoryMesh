"""secure history cutover fence permissions

Revision ID: a91f7c2d6e40
Revises: f85e596e0925
"""

from typing import Sequence, Union
from alembic import op

revision: str = "a91f7c2d6e40"
down_revision: Union[str, Sequence[str], None] = "f85e596e0925"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.memorymesh_history_cutover_fence()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $function$
        DECLARE
            target_tenant uuid;
            old_tenant uuid;
            gate_status text;
            table_owner text;
            backfill_allowed boolean;
        BEGIN
            IF TG_TABLE_NAME = 'tenants' THEN
                target_tenant := COALESCE(
                    (to_jsonb(NEW)->>'id')::uuid,
                    (to_jsonb(OLD)->>'id')::uuid
                );
                old_tenant := CASE WHEN TG_OP = 'UPDATE'
                    THEN (to_jsonb(OLD)->>'id')::uuid
                    ELSE target_tenant
                END;
                IF TG_OP = 'UPDATE'
                   AND (to_jsonb(NEW)->>'id')::uuid <> old_tenant THEN
                    RAISE EXCEPTION 'tenant identity is immutable';
                END IF;
                IF TG_OP = 'INSERT' THEN
                    RETURN NEW;
                END IF;
            ELSE
                target_tenant := COALESCE(
                    (to_jsonb(NEW)->>'tenant_id')::uuid,
                    (to_jsonb(OLD)->>'tenant_id')::uuid
                );
                old_tenant := CASE WHEN TG_OP = 'UPDATE'
                    THEN (to_jsonb(OLD)->>'tenant_id')::uuid
                    ELSE target_tenant
                END;
                IF TG_OP = 'UPDATE' AND old_tenant <> target_tenant THEN
                    RAISE EXCEPTION 'tenant ownership is immutable';
                END IF;
            END IF;

            SELECT status INTO gate_status
            FROM public.tenant_history_cutovers
            WHERE tenant_id = target_tenant
            FOR SHARE;

            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant history gate is missing; write rejected';
            END IF;

            IF gate_status = 'active' THEN
                IF EXISTS (
                    SELECT 1 FROM pg_catalog.pg_roles
                    WHERE rolname = 'memorymesh_versioned_runtime'
                ) AND session_user <> 'memorymesh_versioned_runtime' THEN
                    SELECT pg_catalog.pg_get_userbyid(relowner)
                    INTO table_owner
                    FROM pg_catalog.pg_class
                    WHERE oid = TG_RELID;

                    IF session_user <> table_owner THEN
                        RAISE EXCEPTION
                            'legacy runtime credentials are fenced after history cutover';
                    END IF;
                END IF;

                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                ELSE
                    RETURN NEW;
                END IF;
            END IF;

            SELECT pg_catalog.pg_get_userbyid(relowner)
            INTO table_owner
            FROM pg_catalog.pg_class
            WHERE oid = TG_RELID;

            backfill_allowed := session_user = table_owner
                AND current_setting('memorymesh.history_backfill', true) = 'on';

            IF backfill_allowed THEN
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                ELSE
                    RETURN NEW;
                END IF;
            END IF;

            RAISE EXCEPTION 'tenant history is fenced for baseline cutover';
        END
        $function$
    """)


def downgrade() -> None:
    op.execute("""
        ALTER FUNCTION public.memorymesh_history_cutover_fence()
        SECURITY INVOKER
    """)
    op.execute("""
        ALTER FUNCTION public.memorymesh_history_cutover_fence()
        RESET search_path
    """)
