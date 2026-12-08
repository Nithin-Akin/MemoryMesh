"""add immutable claim, conflict and decision versions

Revision ID: b45d89a16f02
Revises: a6c3f18d2b40
Create Date: 2026-12-06

This is an additive schema expansion only. It deliberately does not backfill
existing mutable rows: the project does not yet have a deployed write fence and
drained-writer cutover. A later, separately reviewed cutover must baseline a
stable manifest while writes are fenced.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b45d89a16f02"
down_revision: str | Sequence[str] | None = "a6c3f18d2b40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_tenant_history_events_revision_operation",
        "tenant_history_events",
        ["tenant_id", "revision", "operation_id"],
    )
    op.create_table(
        "claim_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("system_revision_from", sa.BigInteger(), nullable=False),
        sa.Column("system_revision_to", sa.BigInteger(), nullable=True),
        sa.Column("system_valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("subject_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("subject_entity_name", sa.Text(), nullable=False),
        sa.Column("predicate", sa.String(length=150), nullable=False),
        sa.Column("object_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("object_entity_name", sa.Text(), nullable=True),
        sa.Column("object_value", sa.Text(), nullable=True),
        sa.Column("object_data", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=False),
        sa.Column("valid_from_state", sa.String(length=12), nullable=False),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("valid_to_state", sa.String(length=12), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("scope", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("scope_normalization_version", sa.String(length=20), nullable=True),
        sa.CheckConstraint("version_no > 0", name="ck_claim_versions_version_no"),
        sa.CheckConstraint("system_revision_from > 0", name="ck_claim_versions_start_revision"),
        sa.CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_claim_versions_system_period",
        ),
        sa.CheckConstraint(
            "(valid_from_state = 'known' AND valid_from IS NOT NULL) OR "
            "(valid_from_state IN ('unknown', 'unbounded') AND valid_from IS NULL)",
            name="ck_claim_versions_valid_from_state",
        ),
        sa.CheckConstraint(
            "(valid_to_state = 'known' AND valid_to IS NOT NULL) OR "
            "(valid_to_state IN ('unknown', 'unbounded') AND valid_to IS NULL)",
            name="ck_claim_versions_valid_to_state",
        ),
        sa.CheckConstraint(
            "valid_from_state != 'known' OR valid_to_state != 'known' OR "
            "valid_to > valid_from",
            name="ck_claim_versions_valid_period",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'merged', 'retracted')",
            name="ck_claim_versions_status",
        ),
        sa.CheckConstraint(
            "scope IS NULL OR jsonb_typeof(scope) = 'object'",
            name="ck_claim_versions_scope_object",
        ),
        sa.CheckConstraint("confidence >= 0 AND confidence <= 1", name="ck_claim_versions_confidence"),
        sa.CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_claim_versions_snapshot_hash"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "claim_id"], ["claims.tenant_id", "claims.id"],
            name="fk_claim_versions_claim", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "subject_entity_id"], ["entities.tenant_id", "entities.id"],
            name="fk_claim_versions_subject_entity", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "object_entity_id"], ["entities.tenant_id", "entities.id"],
            name="fk_claim_versions_object_entity", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            name="fk_claim_versions_start_event",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_claim_versions_end_event",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_claim_versions"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_claim_versions_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "id", "claim_id", name="uq_claim_versions_tenant_id_claim"),
        sa.UniqueConstraint("tenant_id", "claim_id", "version_no", name="uq_claim_versions_number"),
        sa.UniqueConstraint("tenant_id", "claim_id", "system_revision_from", name="uq_claim_versions_claim_revision"),
    )
    op.create_index(
        "uq_claim_versions_current", "claim_versions", ["tenant_id", "claim_id"],
        unique=True, postgresql_where=sa.text("system_revision_to IS NULL"),
    )
    op.create_index(
        "ix_claim_versions_asof", "claim_versions",
        ["tenant_id", "claim_id", "system_revision_from", "system_revision_to"],
    )
    op.create_index(
        "ix_claim_versions_subject_predicate_status", "claim_versions",
        ["tenant_id", "subject_entity_id", "predicate", "status"],
    )

    op.create_unique_constraint(
        "uq_evidence_tenant_id_claim_id", "evidence", ["tenant_id", "id", "claim_id"]
    )
    op.create_table(
        "claim_version_evidence",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("claim_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "claim_version_id", "claim_id"],
            ["claim_versions.tenant_id", "claim_versions.id", "claim_versions.claim_id"],
            name="fk_claim_version_evidence_version", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "evidence_id", "claim_id"],
            ["evidence.tenant_id", "evidence.id", "evidence.claim_id"],
            name="fk_claim_version_evidence_evidence", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_claim_version_evidence"),
        sa.UniqueConstraint("tenant_id", "claim_version_id", "evidence_id", name="uq_claim_version_evidence"),
    )
    op.create_index(
        "ix_claim_version_evidence_version", "claim_version_evidence",
        ["tenant_id", "claim_version_id"],
    )

    op.create_table(
        "conflict_case_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conflict_case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("system_revision_from", sa.BigInteger(), nullable=False),
        sa.Column("system_revision_to", sa.BigInteger(), nullable=True),
        sa.Column("system_valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("conflict_type", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("severity", sa.String(length=20), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("associated_claim_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("version_no > 0", name="ck_conflict_case_versions_version_no"),
        sa.CheckConstraint("system_revision_from > 0", name="ck_conflict_case_versions_start_revision"),
        sa.CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_conflict_case_versions_system_period",
        ),
        sa.CheckConstraint("status IN ('open', 'under_review', 'resolved', 'dismissed')", name="ck_conflict_case_versions_status"),
        sa.CheckConstraint("severity IN ('low', 'medium', 'high')", name="ck_conflict_case_versions_severity"),
        sa.CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_conflict_case_versions_snapshot_hash"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id"], ["conflict_cases.tenant_id", "conflict_cases.id"],
            name="fk_conflict_case_versions_case", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            name="fk_conflict_case_versions_start_event",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_conflict_case_versions_end_event",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conflict_case_versions"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_conflict_case_versions_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "conflict_case_id", "version_no", name="uq_conflict_case_versions_number"),
        sa.UniqueConstraint("tenant_id", "conflict_case_id", "system_revision_from", name="uq_conflict_case_versions_case_revision"),
    )
    op.create_index(
        "uq_conflict_case_versions_current", "conflict_case_versions",
        ["tenant_id", "conflict_case_id"], unique=True,
        postgresql_where=sa.text("system_revision_to IS NULL"),
    )

    op.create_table(
        "conflict_case_version_claims",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("conflict_case_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conflict_case_version_id"],
            ["conflict_case_versions.tenant_id", "conflict_case_versions.id"],
            name="fk_conflict_case_version_claims_version", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "claim_id"], ["claims.tenant_id", "claims.id"],
            name="fk_conflict_case_version_claims_claim", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "conflict_case_version_id", "claim_id",
            name="pk_conflict_case_version_claims",
        ),
    )
    op.create_index(
        "ix_conflict_case_version_claims_claim", "conflict_case_version_claims",
        ["tenant_id", "claim_id"],
    )

    op.create_table(
        "memory_decision_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("decision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("system_revision_from", sa.BigInteger(), nullable=False),
        sa.Column("system_revision_to", sa.BigInteger(), nullable=True),
        sa.Column("system_valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=False),
        sa.Column("conflict_case_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("selected_claim_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("decision_type", sa.String(length=20), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("decision_method", sa.String(length=50), nullable=False),
        sa.Column("decided_by", sa.String(length=100), nullable=False),
        sa.Column("confidence", sa.Numeric(precision=4, scale=3), nullable=True),
        sa.Column("decision_metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("version_no > 0", name="ck_memory_decision_versions_version_no"),
        sa.CheckConstraint("system_revision_from > 0", name="ck_memory_decision_versions_start_revision"),
        sa.CheckConstraint(
            "decision_type IN ('accept', 'reject', 'supersede', 'defer', 'dismiss')",
            name="ck_memory_decision_versions_decision_type",
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_memory_decision_versions_confidence",
        ),
        sa.CheckConstraint(
            "(decision_type IN ('accept', 'reject', 'supersede') "
            "AND selected_claim_id IS NOT NULL) OR "
            "(decision_type IN ('defer', 'dismiss') AND selected_claim_id IS NULL)",
            name="ck_memory_decision_versions_selected_claim",
        ),
        sa.CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_memory_decision_versions_system_period",
        ),
        sa.CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_memory_decision_versions_snapshot_hash"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "decision_id"], ["memory_decisions.tenant_id", "memory_decisions.id"],
            name="fk_memory_decision_versions_decision", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id"], ["conflict_cases.tenant_id", "conflict_cases.id"],
            name="fk_memory_decision_versions_conflict", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "selected_claim_id"], ["claims.tenant_id", "claims.id"],
            name="fk_memory_decision_versions_selected_claim", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id", "selected_claim_id"],
            ["conflict_case_claims.tenant_id", "conflict_case_claims.conflict_case_id", "conflict_case_claims.claim_id"],
            name="fk_memory_decision_versions_selected_case_claim",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            name="fk_memory_decision_versions_start_event",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_memory_decision_versions_end_event",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_memory_decision_versions"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_memory_decision_versions_tenant_id_id"),
        sa.UniqueConstraint("tenant_id", "decision_id", "version_no", name="uq_memory_decision_versions_number"),
        sa.UniqueConstraint("tenant_id", "decision_id", "system_revision_from", name="uq_memory_decision_versions_decision_revision"),
    )
    op.create_index(
        "uq_memory_decision_versions_current", "memory_decision_versions",
        ["tenant_id", "decision_id"], unique=True,
        postgresql_where=sa.text("system_revision_to IS NULL"),
    )

    op.create_table(
        "memory_decision_version_evidence",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("memory_decision_version_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id", "memory_decision_version_id"],
            ["memory_decision_versions.tenant_id", "memory_decision_versions.id"],
            name="fk_memory_decision_version_evidence_version", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "evidence_id"], ["evidence.tenant_id", "evidence.id"],
            name="fk_memory_decision_version_evidence_evidence", ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "memory_decision_version_id", "evidence_id",
            name="pk_memory_decision_version_evidence",
        ),
    )
    op.create_index(
        "ix_memory_decision_version_evidence_version",
        "memory_decision_version_evidence",
        ["tenant_id", "memory_decision_version_id"],
    )

    op.execute(
        """
        CREATE FUNCTION memorymesh_guard_immutable_version()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1 THEN
                RETURN OLD;
            END IF;
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'historical version rows cannot be deleted';
            END IF;
            IF (to_jsonb(NEW) - 'system_valid_to' - 'system_revision_to')
               IS DISTINCT FROM
               (to_jsonb(OLD) - 'system_valid_to' - 'system_revision_to') THEN
                RAISE EXCEPTION 'historical version payload is immutable';
            END IF;
            IF OLD.system_revision_to IS NOT NULL
               OR NEW.system_revision_to IS NULL
               OR NEW.system_valid_to IS NULL
               OR NEW.system_revision_to <= OLD.system_revision_from
               OR (NEW.system_valid_to, NEW.system_revision_to)
                  <= (OLD.system_valid_from, OLD.system_revision_from) THEN
                RAISE EXCEPTION 'a version end boundary may be set exactly once to a later system point';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                WHERE event.tenant_id = NEW.tenant_id
                  AND event.revision = NEW.system_revision_to
                  AND event.system_timestamp = NEW.system_valid_to
            ) THEN
                RAISE EXCEPTION 'version end boundary must reference its tenant revision event';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE FUNCTION memorymesh_check_version_start()
        RETURNS trigger AS $$
        DECLARE
            aggregate_column text;
            aggregate_identifier uuid;
            has_overlap boolean;
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                WHERE event.tenant_id = NEW.tenant_id
                  AND event.revision = NEW.system_revision_from
                  AND event.operation_id = NEW.change_operation_id
                  AND event.system_timestamp = NEW.system_valid_from
            ) THEN
                RAISE EXCEPTION 'version start must match its tenant operation event';
            END IF;
            IF TG_TABLE_NAME = 'claim_versions' THEN
                aggregate_column := 'claim_id';
                aggregate_identifier := NEW.claim_id;
            ELSIF TG_TABLE_NAME = 'conflict_case_versions' THEN
                aggregate_column := 'conflict_case_id';
                aggregate_identifier := NEW.conflict_case_id;
            ELSE
                aggregate_column := 'decision_id';
                aggregate_identifier := NEW.decision_id;
            END IF;
            EXECUTE format(
                'SELECT EXISTS (SELECT 1 FROM %I existing '
                'WHERE existing.tenant_id = $1 AND existing.%I = $2 '
                'AND (existing.system_revision_to IS NULL '
                'OR $3 < existing.system_revision_to) '
                'AND ($4 IS NULL OR existing.system_revision_from < $4))',
                TG_TABLE_NAME,
                aggregate_column
            ) INTO has_overlap USING NEW.tenant_id, aggregate_identifier,
                NEW.system_revision_from, NEW.system_revision_to;
            IF has_overlap THEN
                RAISE EXCEPTION 'historical system-time versions cannot overlap';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("claim_versions", "conflict_case_versions", "memory_decision_versions"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable "
            f"BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_immutable_version()"
        )
        op.execute(
            f"CREATE TRIGGER trg_{table}_start_event "
            f"BEFORE INSERT ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_check_version_start()"
        )

    op.execute(
        """
        CREATE FUNCTION memorymesh_reject_history_mutation()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' AND pg_trigger_depth() > 1 THEN
                RETURN OLD;
            END IF;
            RAISE EXCEPTION 'historical attribution rows are append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("claim_version_evidence", "conflict_case_version_claims", "memory_decision_version_evidence"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_append_only "
            f"BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_reject_history_mutation()"
        )


def downgrade() -> None:
    # Version rows are historical records; never silently discard them.
    bind = op.get_bind()
    for table in ("memory_decision_versions", "conflict_case_versions", "claim_versions"):
        if bind.execute(sa.text(f"SELECT EXISTS (SELECT 1 FROM {table})")).scalar():
            raise RuntimeError(
                f"Cannot downgrade while {table} contains historical data"
            )
    for table in ("memory_decision_versions", "conflict_case_versions", "claim_versions"):
        op.execute(f"DROP TRIGGER trg_{table}_immutable ON {table}")
        op.execute(f"DROP TRIGGER trg_{table}_start_event ON {table}")
    for table in ("claim_version_evidence", "conflict_case_version_claims", "memory_decision_version_evidence"):
        op.execute(f"DROP TRIGGER trg_{table}_append_only ON {table}")
    op.execute("DROP FUNCTION memorymesh_reject_history_mutation()")
    op.execute("DROP FUNCTION memorymesh_check_version_start()")
    op.execute("DROP FUNCTION memorymesh_guard_immutable_version()")
    op.drop_index("ix_memory_decision_version_evidence_version", table_name="memory_decision_version_evidence")
    op.drop_table("memory_decision_version_evidence")
    op.drop_index("uq_memory_decision_versions_current", table_name="memory_decision_versions")
    op.drop_table("memory_decision_versions")
    op.drop_index("ix_conflict_case_version_claims_claim", table_name="conflict_case_version_claims")
    op.drop_table("conflict_case_version_claims")
    op.drop_index("uq_conflict_case_versions_current", table_name="conflict_case_versions")
    op.drop_table("conflict_case_versions")
    op.drop_index("ix_claim_version_evidence_version", table_name="claim_version_evidence")
    op.drop_table("claim_version_evidence")
    op.drop_index("ix_claim_versions_subject_predicate_status", table_name="claim_versions")
    op.drop_index("ix_claim_versions_asof", table_name="claim_versions")
    op.drop_index("uq_claim_versions_current", table_name="claim_versions")
    op.drop_table("claim_versions")
    op.drop_constraint(
        "uq_evidence_tenant_id_claim_id", "evidence", type_="unique"
    )
    op.drop_constraint(
        "uq_tenant_history_events_revision_operation",
        "tenant_history_events",
        type_="unique",
    )
