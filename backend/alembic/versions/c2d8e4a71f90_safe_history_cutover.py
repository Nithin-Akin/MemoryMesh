"""Add database-enforced tenant history cutover fences and manifests.

Revision ID: c2d8e4a71f90
Revises: b0a6d7c2e941
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "c2d8e4a71f90"
down_revision: str | Sequence[str] | None = "b0a6d7c2e941"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenant_history_cutovers",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(20), server_default="active", nullable=False),
        sa.Column("baseline_revision", sa.BigInteger(), nullable=True),
        sa.Column("baseline_operation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("baseline_system_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.Column("manifest_count", sa.BigInteger(), nullable=True),
        sa.Column("manifest_sha256", sa.String(64), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('active', 'fenced', 'backfilling', 'ready')",
            name="ck_tenant_history_cutovers_status",
        ),
        sa.CheckConstraint(
            "(status = 'active' AND (baseline_revision IS NULL OR ready_at IS NOT NULL)) OR "
            "(status != 'active' AND baseline_revision IS NOT NULL)",
            name="ck_tenant_history_cutovers_revision_state",
        ),
        sa.CheckConstraint(
            "(baseline_revision IS NULL AND baseline_operation_id IS NULL AND "
            "baseline_system_timestamp IS NULL) OR "
            "(baseline_revision IS NOT NULL AND baseline_operation_id IS NOT NULL AND "
            "baseline_system_timestamp IS NOT NULL)",
            name="ck_tenant_history_cutovers_assignment",
        ),
        sa.CheckConstraint(
            "(status IN ('fenced', 'backfilling') AND ready_at IS NULL) OR "
            "status = 'active' OR (status = 'ready' AND ready_at IS NOT NULL)",
            name="ck_tenant_history_cutovers_ready_at",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="RESTRICT",
            name="fk_tenant_history_cutovers_tenant",
        ),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_tenant_history_cutovers"),
    )
    op.create_table(
        "tenant_history_baseline_manifest",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("aggregate_type", sa.String(20), nullable=False),
        sa.Column("aggregate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("snapshot_sha256", sa.String(64), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default="{}", nullable=False),
        sa.CheckConstraint(
            "aggregate_type IN ('claim', 'conflict', 'decision')",
            name="ck_tenant_history_baseline_manifest_type",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"], ["tenant_history_cutovers.tenant_id"],
            ondelete="RESTRICT", name="fk_tenant_history_baseline_manifest_cutover",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "aggregate_type", "aggregate_id",
            name="pk_tenant_history_baseline_manifest",
        ),
        sa.CheckConstraint("source_sha256 ~ '^[0-9a-f]{64}$'", name="ck_history_manifest_source_hash"),
        sa.CheckConstraint(
            "snapshot_sha256 IS NULL OR snapshot_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_history_manifest_snapshot_hash",
        ),
        sa.CheckConstraint(
            "(processed_at IS NULL AND snapshot_sha256 IS NULL) OR "
            "(processed_at IS NOT NULL AND snapshot_sha256 IS NOT NULL)",
            name="ck_tenant_history_baseline_manifest_processed",
        ),
    )
    op.create_index(
        "ix_tenant_history_baseline_manifest_pending",
        "tenant_history_baseline_manifest",
        ["tenant_id", "processed_at", "aggregate_type", "aggregate_id"],
    )
    op.execute(
        "INSERT INTO tenant_history_cutovers (tenant_id, status) "
        "SELECT id, 'active' FROM tenants ON CONFLICT (tenant_id) DO NOTHING"
    )

    op.execute(
        """
        CREATE FUNCTION memorymesh_history_cutover_fence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            target_tenant uuid;
            old_tenant uuid;
            gate_status text;
            table_owner text;
            backfill_allowed boolean;
        BEGIN
            IF TG_TABLE_NAME = 'tenants' THEN
                target_tenant := COALESCE((to_jsonb(NEW)->>'id')::uuid,
                                          (to_jsonb(OLD)->>'id')::uuid);
                old_tenant := CASE WHEN TG_OP = 'UPDATE'
                    THEN (to_jsonb(OLD)->>'id')::uuid ELSE target_tenant END;
                IF TG_OP = 'UPDATE' AND (to_jsonb(NEW)->>'id')::uuid <> old_tenant THEN
                    RAISE EXCEPTION 'tenant identity is immutable';
                END IF;
                IF TG_OP = 'INSERT' THEN
                    RETURN NEW;
                END IF;
            ELSE
                target_tenant := COALESCE((to_jsonb(NEW)->>'tenant_id')::uuid,
                                          (to_jsonb(OLD)->>'tenant_id')::uuid);
                old_tenant := CASE WHEN TG_OP = 'UPDATE'
                    THEN (to_jsonb(OLD)->>'tenant_id')::uuid ELSE target_tenant END;
                IF TG_OP = 'UPDATE' AND old_tenant <> target_tenant THEN
                    RAISE EXCEPTION 'tenant ownership is immutable';
                END IF;
            END IF;

            SELECT status INTO gate_status
            FROM tenant_history_cutovers
            WHERE tenant_id = target_tenant
            FOR SHARE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'tenant history gate is missing; write rejected';
            END IF;
            IF gate_status = 'active' THEN
                IF EXISTS (
                    SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_versioned_runtime'
                ) AND session_user <> 'memorymesh_versioned_runtime' THEN
                    SELECT pg_get_userbyid(relowner) INTO table_owner
                    FROM pg_class WHERE oid = TG_RELID;
                    IF session_user <> table_owner THEN
                        RAISE EXCEPTION 'legacy runtime credentials are fenced after history cutover';
                    END IF;
                END IF;
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END IF;

            SELECT pg_get_userbyid(relowner) INTO table_owner
            FROM pg_class WHERE oid = TG_RELID;
            backfill_allowed := current_user = table_owner
                AND current_setting('memorymesh.history_backfill', true) = 'on';
            IF backfill_allowed THEN
                IF TG_OP = 'DELETE' THEN RETURN OLD; ELSE RETURN NEW; END IF;
            END IF;
            RAISE EXCEPTION 'tenant history is fenced for baseline cutover';
        END
        $$
        """
    )

    # Tenant inserts need an active gate row before any subsequent tenant data write.
    op.execute(
        """
        CREATE FUNCTION memorymesh_create_history_cutover_gate() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            INSERT INTO tenant_history_cutovers (tenant_id, status)
            VALUES (NEW.id, 'active') ON CONFLICT (tenant_id) DO NOTHING;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_create_history_gate AFTER INSERT ON tenants "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_create_history_cutover_gate()"
    )

    fenced_tables = (
        "tenants", "episodes", "entities", "claims", "evidence", "conflict_cases",
        "conflict_case_claims", "memory_decisions", "audit_events", "outbox_events",
        "claim_retractions", "claim_retraction_evidence", "claim_merge_keys",
        "claim_merge_operations", "claim_lineage_events", "claim_evidence_attributions",
        "claim_versions", "claim_version_evidence", "conflict_case_versions",
        "conflict_case_version_claims", "memory_decision_versions",
        "memory_decision_version_evidence",
    )
    table_array = "ARRAY[" + ", ".join(f"'{name}'" for name in fenced_tables) + "]"
    op.execute(
        f"""
        DO $$ DECLARE table_name text; BEGIN
            FOREACH table_name IN ARRAY {table_array} LOOP
                IF to_regclass('public.' || quote_ident(table_name)) IS NOT NULL THEN
                    EXECUTE format(
                        'CREATE TRIGGER %I BEFORE INSERT OR UPDATE OR DELETE ON %I '
                        'FOR EACH ROW EXECUTE FUNCTION memorymesh_history_cutover_fence()',
                        'trg_history_cutover_' || table_name, table_name
                    );
                END IF;
            END LOOP;
        END $$
        """
    )

    # Once a tenant is explicitly cut over, any ordinary projection mutation
    # must have its same-revision snapshot by transaction commit. Legacy tenants
    # remain writable before cutover; while fenced, the row-level gate above
    # rejects writes regardless of caller.
    op.execute(
        """
        CREATE FUNCTION memorymesh_require_projection_version() RETURNS trigger
        LANGUAGE plpgsql AS $$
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
            SELECT status, tenant_history_cutovers.baseline_revision
              INTO gate_status, baseline_revision
              FROM tenant_history_cutovers
             WHERE tenant_id = target_tenant;
            IF NOT FOUND OR gate_status <> 'active' THEN
                RAISE EXCEPTION 'tenant history is not open for versioned writes';
            END IF;
            IF baseline_revision IS NULL THEN
                RETURN NULL;
            END IF;
            SELECT revision INTO allocated_revision
              FROM tenant_history_clocks WHERE tenant_id = target_tenant;
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                 WHERE event.tenant_id = target_tenant
                   AND event.revision = allocated_revision
                   AND event.xmin::text = pg_current_xact_id()::text
            ) THEN
                RAISE EXCEPTION 'versioned projection mutation requires a revision allocated in this transaction';
            END IF;
            IF TG_TABLE_NAME = 'claims' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM claim_versions
                     WHERE tenant_id = target_tenant AND claim_id = aggregate_id
                       AND system_revision_from = allocated_revision
                       AND system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'conflict_cases' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM conflict_case_versions
                     WHERE tenant_id = target_tenant AND conflict_case_id = aggregate_id
                       AND system_revision_from = allocated_revision
                       AND system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'memory_decisions' THEN
                aggregate_id := (to_jsonb(NEW)->>'id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM memory_decision_versions
                     WHERE tenant_id = target_tenant AND decision_id = aggregate_id
                       AND system_revision_from = allocated_revision
                       AND system_revision_to IS NULL
                ) INTO has_version;
            ELSIF TG_TABLE_NAME = 'conflict_case_claims' THEN
                aggregate_id := (to_jsonb(NEW)->>'conflict_case_id')::uuid;
                SELECT EXISTS (
                    SELECT 1 FROM conflict_case_versions AS version
                    JOIN conflict_case_version_claims AS link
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
        $$
        """
    )
    for table_name in ("claims", "conflict_cases", "memory_decisions", "conflict_case_claims"):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER trg_versioned_projection_{table_name} "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table_name} "
            "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
            "EXECUTE FUNCTION memorymesh_require_projection_version()"
        )

    # Use a distinct principal for the versioned binary. Old runtime credentials
    # lose DML and default privileges, and cannot resume after a tenant cutover.
    op.execute(
        """
        DO $$
        DECLARE owner_name text := current_user;
        BEGIN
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
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_clocks
                    FROM memorymesh_versioned_runtime;
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_events
                    FROM memorymesh_versioned_runtime;
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_cutovers
                    FROM memorymesh_versioned_runtime;
                REVOKE INSERT, UPDATE, DELETE ON tenant_history_baseline_manifest
                    FROM memorymesh_versioned_runtime;
                GRANT SELECT ON tenant_history_cutovers TO memorymesh_versioned_runtime;
                GRANT EXECUTE ON FUNCTION
                    memorymesh_allocate_tenant_revision(uuid, uuid, text)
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
            END IF;
        END $$
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "History cutover gates and baselines are durable operational state; "
        "this migration is forward-only."
    )
