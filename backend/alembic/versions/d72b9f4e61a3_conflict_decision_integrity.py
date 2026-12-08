"""enforce conflict decision integrity and idempotency

Revision ID: d72b9f4e61a3
Revises: c41f7a9d2e60
Create Date: 2026-12-05

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "d72b9f4e61a3"
down_revision: str | Sequence[str] | None = "c41f7a9d2e60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    connection = op.get_bind()
    invalid_decisions = connection.execute(
        sa.text(
            "SELECT decision.id "
            "FROM memory_decisions AS decision "
            "LEFT JOIN conflict_case_claims AS association "
            "ON association.tenant_id = decision.tenant_id "
            "AND association.conflict_case_id = decision.conflict_case_id "
            "AND association.claim_id = decision.selected_claim_id "
            "WHERE (decision.decision_type IN ('accept', 'reject', 'supersede') "
            "AND (decision.selected_claim_id IS NULL OR association.claim_id IS NULL)) "
            "OR (decision.decision_type IN ('defer', 'dismiss') "
            "AND decision.selected_claim_id IS NOT NULL) "
            "ORDER BY decision.id"
        )
    ).scalars().all()
    if invalid_decisions:
        raise RuntimeError(
            "Cannot add conflict decision integrity constraints: existing decision "
            f"records violate selected-claim rules: {invalid_decisions}"
        )

    op.add_column(
        "memory_decisions",
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
    )
    connection.execute(
        sa.text(
            "UPDATE memory_decisions "
            "SET idempotency_key = 'legacy-' || id::text "
            "WHERE idempotency_key IS NULL"
        )
    )
    op.alter_column("memory_decisions", "idempotency_key", nullable=False)
    op.create_check_constraint(
        "ck_memory_decisions_selected_claim_required",
        "memory_decisions",
        "(decision_type IN ('accept', 'reject', 'supersede') "
        "AND selected_claim_id IS NOT NULL) OR "
        "(decision_type IN ('defer', 'dismiss') AND selected_claim_id IS NULL)",
    )
    op.create_foreign_key(
        "fk_memory_decisions_selected_case_claim",
        "memory_decisions",
        "conflict_case_claims",
        ["tenant_id", "conflict_case_id", "selected_claim_id"],
        ["tenant_id", "conflict_case_id", "claim_id"],
        deferrable=True,
        initially="DEFERRED",
    )
    op.create_unique_constraint(
        "uq_memory_decisions_tenant_case_idempotency",
        "memory_decisions",
        ["tenant_id", "conflict_case_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_memory_decisions_tenant_case_idempotency",
        "memory_decisions",
        type_="unique",
    )
    op.drop_constraint(
        "fk_memory_decisions_selected_case_claim",
        "memory_decisions",
        type_="foreignkey",
    )
    op.drop_constraint(
        "ck_memory_decisions_selected_claim_required",
        "memory_decisions",
        type_="check",
    )
    op.drop_column("memory_decisions", "idempotency_key")
