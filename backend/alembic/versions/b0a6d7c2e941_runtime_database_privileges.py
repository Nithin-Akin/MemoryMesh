"""Grant a restricted runtime role access to the application schema.

Revision ID: b0a6d7c2e941
Revises: 9b3f42c7d1a6
Create Date: 2026-12-06

The role is provisioned by the PostgreSQL initialization script for fresh
Compose deployments. Disposable development databases without that role keep
their existing test connection behavior.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "b0a6d7c2e941"
down_revision: str | Sequence[str] | None = "9b3f42c7d1a6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        DO $$
        DECLARE
            database_name text := current_database();
            owner_name text := current_user;
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_runtime') THEN
                EXECUTE format('GRANT CONNECT ON DATABASE %I TO memorymesh_runtime', database_name);
                GRANT USAGE ON SCHEMA public TO memorymesh_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public
                    TO memorymesh_runtime;
                GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public
                    TO memorymesh_runtime;
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_clocks
                    FROM memorymesh_runtime;
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_events
                    FROM memorymesh_runtime;
                GRANT EXECUTE ON FUNCTION
                    memorymesh_allocate_tenant_revision(uuid, uuid, text)
                    TO memorymesh_runtime;
                EXECUTE format(
                    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                    'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO memorymesh_runtime',
                    owner_name
                );
                EXECUTE format(
                    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                    'GRANT USAGE, SELECT ON SEQUENCES TO memorymesh_runtime',
                    owner_name
                );
            END IF;
        END
        $$
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "Runtime database privilege hardening is forward-only; revoking it can "
        "break or weaken deployed application access."
    )
