"""Add explicit, auditable claim retractions.

Revision ID: 4d62c91e7a35
Revises: 2a7c5b4e91d0
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "4d62c91e7a35"
down_revision: str | Sequence[str] | None = "2a7c5b4e91d0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_claims_status", "claims", type_="check")
    op.create_check_constraint(
        "ck_claims_status",
        "claims",
        "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'retracted')",
    )
    op.drop_constraint("ck_claim_versions_status", "claim_versions", type_="check")
    op.create_check_constraint(
        "ck_claim_versions_status",
        "claim_versions",
        "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'merged', 'retracted')",
    )

    op.create_table(
        "claim_retractions",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("prior_claim_version_id", sa.Uuid(), nullable=False),
        sa.Column("idempotency_key", sa.String(255), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("rationale", sa.Text(), nullable=False),
        sa.Column("actor_id", sa.String(255), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("tenant_revision", sa.BigInteger(), nullable=False),
        sa.Column("retracted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "reason_code IN ('source_correction', 'source_withdrawal', 'extraction_error', "
            "'duplicate_identity_error', 'reviewer_withdrawal')",
            name="ck_claim_retractions_reason",
        ),
        sa.CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'", name="ck_claim_retractions_request_hash"
        ),
        sa.PrimaryKeyConstraint("id", name="pk_claim_retractions"),
        sa.UniqueConstraint(
            "tenant_id", "id", "claim_id", name="uq_claim_retractions_tenant_id_claim"
        ),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_claim_retractions_idempotency"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_retractions_claim",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "prior_claim_version_id", "claim_id"],
            ["claim_versions.tenant_id", "claim_versions.id", "claim_versions.claim_id"],
            ondelete="RESTRICT", name="fk_claim_retractions_prior_version",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "tenant_revision", "operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            ondelete="RESTRICT", name="fk_claim_retractions_history_event",
        ),
    )
    op.create_index(
        "ix_claim_retractions_tenant_claim_revision",
        "claim_retractions",
        ["tenant_id", "claim_id", "tenant_revision"],
    )

    op.create_table(
        "claim_retraction_evidence",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("retraction_id", sa.Uuid(), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint(
            "tenant_id", "retraction_id", "evidence_id",
            name="pk_claim_retraction_evidence",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "retraction_id", "claim_id"],
            ["claim_retractions.tenant_id", "claim_retractions.id", "claim_retractions.claim_id"],
            ondelete="RESTRICT", name="fk_claim_retraction_evidence_retraction",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "evidence_id", "claim_id"],
            ["evidence.tenant_id", "evidence.id", "evidence.claim_id"],
            ondelete="RESTRICT", name="fk_claim_retraction_evidence_evidence",
        ),
    )
    op.execute(
        "CREATE TRIGGER trg_claim_retractions_immutable "
        "BEFORE UPDATE OR DELETE ON claim_retractions "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_reject_history_mutation()"
    )
    op.execute(
        "CREATE TRIGGER trg_claim_retraction_evidence_immutable "
        "BEFORE UPDATE OR DELETE ON claim_retraction_evidence "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_reject_history_mutation()"
    )


def downgrade() -> None:
    raise RuntimeError("Claim retractions are forward-only and preserve durable history.")
