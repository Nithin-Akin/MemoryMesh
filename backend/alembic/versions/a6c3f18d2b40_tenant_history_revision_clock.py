"""add tenant history revision clock

Revision ID: a6c3f18d2b40
Revises: d72b9f4e61a3
Create Date: 2026-12-06

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a6c3f18d2b40"
down_revision: str | Sequence[str] | None = "d72b9f4e61a3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tenant_history_clocks",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("effective_system_timestamp", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("revision >= 0", name="ck_tenant_history_clocks_revision"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_tenant_history_clocks_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", name="pk_tenant_history_clocks"),
    )
    op.create_table(
        "tenant_history_events",
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("operation_id", sa.Uuid(), nullable=False),
        sa.Column("operation_type", sa.String(length=100), nullable=False),
        sa.Column("system_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision > 0", name="ck_tenant_history_events_revision"),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_tenant_history_events_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id", "revision", name="pk_tenant_history_events"
        ),
        sa.UniqueConstraint(
            "tenant_id", "operation_id", name="uq_tenant_history_events_operation"
        ),
    )
    op.execute(
        sa.text(
            "INSERT INTO tenant_history_clocks (tenant_id, revision) "
            "SELECT id, 0 FROM tenants"
        )
    )
    op.add_column(
        "audit_events", sa.Column("tenant_revision", sa.BigInteger(), nullable=True)
    )
    op.create_foreign_key(
        "fk_audit_events_tenant_revision",
        "audit_events",
        "tenant_history_events",
        ["tenant_id", "tenant_revision"],
        ["tenant_id", "revision"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_audit_events_tenant_revision", "audit_events", type_="foreignkey"
    )
    op.drop_column("audit_events", "tenant_revision")
    op.drop_table("tenant_history_events")
    op.drop_table("tenant_history_clocks")
