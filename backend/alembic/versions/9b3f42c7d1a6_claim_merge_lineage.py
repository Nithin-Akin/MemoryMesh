"""Add canonical claim merge lineage and temporal evidence attribution.

Revision ID: 9b3f42c7d1a6
Revises: 8c4e1d7a6b20
Create Date: 2026-12-06

This is additive. Existing claims and evidence remain separate and are not
backfilled into merge groups.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9b3f42c7d1a6"
down_revision: str | Sequence[str] | None = "8c4e1d7a6b20"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_claims_status", "claims", type_="check")
    op.create_check_constraint(
        "ck_claims_status",
        "claims",
        "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'retracted', 'merged')",
    )

    op.create_table(
        "claim_merge_keys",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("identity_hash", sa.String(length=64), nullable=False),
        sa.Column("identity_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.CheckConstraint("identity_hash ~ '^[0-9a-f]{64}$'", name="ck_claim_merge_keys_hash"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT", name="fk_claim_merge_keys_tenant"),
        sa.PrimaryKeyConstraint("tenant_id", "identity_hash", name="pk_claim_merge_keys"),
    )
    op.create_table(
        "claim_merge_operations",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("candidate_claim_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("canonical_claim_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("parent_operation_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("identity_hash", sa.String(length=64), nullable=True),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("outcome_reason", sa.Text(), nullable=True),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_revision", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("operation_kind IN ('merge', 'reverse')", name="ck_claim_merge_operations_kind"),
        sa.CheckConstraint("status IN ('completed', 'review_required')", name="ck_claim_merge_operations_status"),
        sa.CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_claim_merge_operations_request_hash"),
        sa.CheckConstraint(
            "(status = 'completed' AND canonical_claim_id IS NOT NULL) OR "
            "(status = 'review_required' AND canonical_claim_id IS NULL)",
            name="ck_claim_merge_operations_canonical_state",
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.id"], ondelete="RESTRICT", name="fk_claim_merge_operations_tenant"),
        sa.ForeignKeyConstraint(["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"], ondelete="RESTRICT", name="fk_claim_merge_operations_canonical_claim"),
        sa.ForeignKeyConstraint(["tenant_id", "parent_operation_id"], ["claim_merge_operations.tenant_id", "claim_merge_operations.id"], ondelete="RESTRICT", name="fk_claim_merge_operations_parent"),
        sa.ForeignKeyConstraint(["tenant_id", "tenant_revision", "operation_id"], ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"], ondelete="RESTRICT", name="fk_claim_merge_operations_history_event"),
        sa.PrimaryKeyConstraint("id", name="pk_claim_merge_operations"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_claim_merge_operations_tenant_id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_claim_merge_operations_idempotency"),
        sa.UniqueConstraint("tenant_id", "parent_operation_id", "operation_kind", name="uq_claim_merge_operations_parent_kind"),
    )
    op.create_table(
        "claim_lineage_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("canonical_claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("merge_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=24), nullable=False),
        sa.Column("prior_status", sa.String(length=20), nullable=True),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_revision", sa.BigInteger(), nullable=False),
        sa.Column("actor_id", sa.String(length=255), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("action IN ('merged_into', 'merge_reversed')", name="ck_claim_lineage_events_action"),
        sa.CheckConstraint("prior_status IS NULL OR prior_status IN ('pending', 'accepted')", name="ck_claim_lineage_events_prior_status"),
        sa.CheckConstraint("source_claim_id <> canonical_claim_id", name="ck_claim_lineage_no_self_link"),
        sa.ForeignKeyConstraint(["tenant_id", "source_claim_id"], ["claims.tenant_id", "claims.id"], ondelete="RESTRICT", name="fk_claim_lineage_events_source_claim"),
        sa.ForeignKeyConstraint(["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"], ondelete="RESTRICT", name="fk_claim_lineage_events_canonical_claim"),
        sa.ForeignKeyConstraint(["tenant_id", "merge_operation_id"], ["claim_merge_operations.tenant_id", "claim_merge_operations.id"], ondelete="RESTRICT", name="fk_claim_lineage_events_merge_operation"),
        sa.ForeignKeyConstraint(["tenant_id", "tenant_revision", "operation_id"], ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"], ondelete="RESTRICT", name="fk_claim_lineage_events_history_event"),
        sa.PrimaryKeyConstraint("id", name="pk_claim_lineage_events"),
        sa.UniqueConstraint("tenant_id", "operation_id", "source_claim_id", "action", name="uq_claim_lineage_events_operation_source_action"),
    )
    op.create_index("ix_claim_lineage_events_source", "claim_lineage_events", ["tenant_id", "source_claim_id", "tenant_revision"])
    op.create_index("ix_claim_lineage_events_canonical", "claim_lineage_events", ["tenant_id", "canonical_claim_id", "tenant_revision"])
    op.create_table(
        "claim_evidence_attributions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("canonical_claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evidence_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("merge_operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("system_revision_from", sa.BigInteger(), nullable=False),
        sa.Column("system_revision_to", sa.BigInteger(), nullable=True),
        sa.Column("system_valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(system_revision_to IS NULL AND system_valid_to IS NULL) OR "
            "(system_revision_to IS NOT NULL AND system_valid_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > (system_valid_from, system_revision_from))",
            name="ck_claim_evidence_attribution_system_period",
        ),
        sa.ForeignKeyConstraint(["tenant_id", "source_claim_id"], ["claims.tenant_id", "claims.id"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_source"),
        sa.ForeignKeyConstraint(["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_canonical"),
        sa.ForeignKeyConstraint(["tenant_id", "evidence_id", "source_claim_id"], ["evidence.tenant_id", "evidence.id", "evidence.claim_id"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_evidence"),
        sa.ForeignKeyConstraint(["tenant_id", "merge_operation_id"], ["claim_merge_operations.tenant_id", "claim_merge_operations.id"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_operation"),
        sa.ForeignKeyConstraint(["tenant_id", "system_revision_from", "operation_id"], ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_start_event"),
        sa.ForeignKeyConstraint(["tenant_id", "system_revision_to"], ["tenant_history_events.tenant_id", "tenant_history_events.revision"], ondelete="RESTRICT", name="fk_claim_evidence_attribution_end_event"),
        sa.PrimaryKeyConstraint("id", name="pk_claim_evidence_attributions"),
        sa.UniqueConstraint("tenant_id", "evidence_id", "canonical_claim_id", "merge_operation_id", name="uq_claim_evidence_attribution_operation"),
    )
    op.create_index(
        "uq_claim_evidence_attribution_current", "claim_evidence_attributions",
        ["tenant_id", "evidence_id", "canonical_claim_id"], unique=True,
        postgresql_where=sa.text("system_revision_to IS NULL"),
    )
    op.create_index(
        "ix_claim_evidence_attribution_asof", "claim_evidence_attributions",
        ["tenant_id", "canonical_claim_id", "system_revision_from", "system_revision_to"],
    )

    op.execute(
        """
        CREATE FUNCTION memorymesh_guard_claim_merge_immutable()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'claim merge keys, operations, and lineage events are append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("claim_merge_keys", "claim_merge_operations", "claim_lineage_events"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_claim_merge_immutable()"
        )
    op.execute(
        """
        CREATE FUNCTION memorymesh_guard_claim_evidence_attribution()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'claim evidence attribution cannot be deleted';
            END IF;
            IF (to_jsonb(NEW) - 'system_revision_to' - 'system_valid_to')
               IS DISTINCT FROM
               (to_jsonb(OLD) - 'system_revision_to' - 'system_valid_to') THEN
                RAISE EXCEPTION 'claim evidence attribution payload is immutable';
            END IF;
            IF OLD.system_revision_to IS NOT NULL OR NEW.system_revision_to IS NULL
               OR NEW.system_valid_to IS NULL
               OR (NEW.system_valid_to, NEW.system_revision_to)
                  <= (OLD.system_valid_from, OLD.system_revision_from) THEN
                RAISE EXCEPTION 'attribution end boundary may be set once to a later system point';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                WHERE event.tenant_id = NEW.tenant_id
                  AND event.revision = NEW.system_revision_to
                  AND event.system_timestamp = NEW.system_valid_to
            ) THEN
                RAISE EXCEPTION 'attribution end must reference its tenant revision event';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER trg_claim_evidence_attributions_guard "
        "BEFORE UPDATE OR DELETE ON claim_evidence_attributions "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_claim_evidence_attribution()"
    )


def downgrade() -> None:
    raise RuntimeError(
        "Claim merge lineage is forward-only; dropping it would erase canonical "
        "identity and evidence provenance history."
    )
