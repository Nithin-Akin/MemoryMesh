"""Remove runtime delete privileges and protect append-only records.

Revision ID: f7a92c4d1e60
Revises: d13f9e71a4b6
"""

from collections.abc import Sequence

from alembic import op

revision: str = "f7a92c4d1e60"
down_revision: str | Sequence[str] | None = "d13f9e71a4b6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_APPEND_ONLY_TABLES = (
    "audit_events",
    "episodes",
    "evidence",
    "claim_versions",
    "claim_version_evidence",
    "conflict_case_versions",
    "conflict_case_version_claims",
    "memory_decision_versions",
    "memory_decision_version_evidence",
    "claim_lineage_events",
    "claim_retractions",
    "claim_retraction_evidence",
    "entity_alias_versions",
)


def upgrade() -> None:
    op.execute(
        """
        DO $permissions$
        DECLARE
            runtime_role constant text := 'memorymesh_versioned_runtime';
            owner_role text := current_user;
            table_name text;
        BEGIN
            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = runtime_role
            ) THEN
                EXECUTE format(
                    'REVOKE DELETE ON ALL TABLES IN SCHEMA public FROM %I',
                    runtime_role
                );
                EXECUTE format(
                    'REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM %I',
                    runtime_role
                );
                EXECUTE format(
                    'REVOKE USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public FROM %I',
                    runtime_role
                );
        """
        + "\n".join(
            "                EXECUTE format('REVOKE UPDATE ON TABLE public.%I FROM %I', "
            f"'{table_name}', runtime_role);"
            for table_name in _APPEND_ONLY_TABLES
        )
        + """
            END IF;

            IF EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = owner_role
            ) AND EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles
                 WHERE rolname = runtime_role
            ) THEN
                EXECUTE format(
                    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                    'REVOKE DELETE ON TABLES FROM %I',
                    owner_role,
                    runtime_role
                );
                EXECUTE format(
                    'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
                    'REVOKE USAGE, SELECT ON SEQUENCES FROM %I',
                    owner_role,
                    runtime_role
                );
            END IF;
        END
        $permissions$
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "Runtime delete privileges are intentionally revoked and must not be "
        "restored by downgrade."
    )
