"""Route tenant history writes through a controlled allocator function.

Revision ID: f3128a6c9d41
Revises: e9c8472b51ad
Create Date: 2026-12-06

Runtime application roles must not own the history tables or the allocator
role. The SECURITY DEFINER function is the only ordinary write path.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f3128a6c9d41"
down_revision: str | Sequence[str] | None = "e9c8472b51ad"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_history_allocator') THEN
                CREATE ROLE memorymesh_history_allocator NOLOGIN;
            END IF;
        END
        $$
        """
    )
    op.execute(
        "GRANT SELECT, INSERT, UPDATE ON tenant_history_clocks "
        "TO memorymesh_history_allocator"
    )
    op.execute(
        "GRANT SELECT, INSERT ON tenant_history_events "
        "TO memorymesh_history_allocator"
    )

    # Only the dedicated function owner may advance a clock or insert a
    # matching event. Initial revision-zero clock creation remains allowed.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION memorymesh_guard_history_clock()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'tenant history clocks cannot be deleted';
            ELSIF TG_OP = 'INSERT' THEN
                IF NEW.revision <> 0 OR NEW.effective_system_timestamp IS NOT NULL THEN
                    RAISE EXCEPTION 'tenant history clocks must start at revision zero';
                END IF;
                RETURN NEW;
            END IF;
            IF current_user <> 'memorymesh_history_allocator' THEN
                RAISE EXCEPTION 'tenant history clocks may only be advanced by the allocator';
            END IF;
            IF NEW.revision <> OLD.revision + 1
               OR NEW.effective_system_timestamp IS NULL
               OR (OLD.effective_system_timestamp IS NOT NULL
                   AND NEW.effective_system_timestamp < OLD.effective_system_timestamp) THEN
                RAISE EXCEPTION 'tenant history clocks may advance once with a nondecreasing timestamp';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION memorymesh_guard_history_event()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'tenant history events are append-only';
            END IF;
            IF current_user <> 'memorymesh_history_allocator' THEN
                RAISE EXCEPTION 'tenant history events may only be inserted by the allocator';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM public.tenant_history_clocks AS clock
                WHERE clock.tenant_id = NEW.tenant_id
                  AND clock.revision = NEW.revision
                  AND clock.effective_system_timestamp = NEW.system_timestamp
            ) THEN
                RAISE EXCEPTION 'history event must match the allocated tenant clock';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )

    op.execute(
        """
        CREATE FUNCTION memorymesh_allocate_tenant_revision(
            requested_tenant_id uuid,
            requested_operation_id uuid,
            requested_operation_type text
        ) RETURNS TABLE(revision bigint, system_timestamp timestamptz)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            prior_revision bigint;
            prior_timestamp timestamptz;
            next_timestamp timestamptz;
        BEGIN
            IF requested_operation_type IS NULL
               OR length(btrim(requested_operation_type)) NOT BETWEEN 1 AND 100 THEN
                RAISE EXCEPTION 'operation_type must contain 1 to 100 characters';
            END IF;
            IF requested_operation_id IS NULL THEN
                RAISE EXCEPTION 'operation_id is required';
            END IF;

            INSERT INTO public.tenant_history_clocks (tenant_id, revision)
            VALUES (requested_tenant_id, 0)
            ON CONFLICT (tenant_id) DO NOTHING;

            SELECT clock.revision, clock.effective_system_timestamp
            INTO prior_revision, prior_timestamp
            FROM public.tenant_history_clocks AS clock
            WHERE clock.tenant_id = requested_tenant_id
            FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant does not exist or its history clock is unavailable';
            END IF;

            next_timestamp := greatest(clock_timestamp(), prior_timestamp);
            revision := prior_revision + 1;
            system_timestamp := next_timestamp;

            UPDATE public.tenant_history_clocks
            SET revision = memorymesh_allocate_tenant_revision.revision,
                effective_system_timestamp = next_timestamp
            WHERE tenant_id = requested_tenant_id;

            INSERT INTO public.tenant_history_events (
                tenant_id, revision, operation_id, operation_type, system_timestamp
            ) VALUES (
                requested_tenant_id, revision, requested_operation_id,
                requested_operation_type, next_timestamp
            );
            RETURN NEXT;
        END
        $$
        """
    )
    op.execute(
        "ALTER FUNCTION memorymesh_allocate_tenant_revision(uuid, uuid, text) "
        "OWNER TO memorymesh_history_allocator"
    )
    op.execute(
        "REVOKE ALL ON FUNCTION memorymesh_allocate_tenant_revision(uuid, uuid, text) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION memorymesh_allocate_tenant_revision(uuid, uuid, text) "
        "TO CURRENT_USER"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Tenant history allocation hardening is forward-only; reverting it "
        "would restore direct clock writes."
    )
