"""support idempotent episode ingestion and unknown occurrence time

Revision ID: 8c12a4d9e6f1
Revises: 5af3c29797ce
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "8c12a4d9e6f1"
down_revision: str | Sequence[str] | None = "5af3c29797ce"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "episodes",
        "occurred_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=True,
    )
    op.add_column(
        "episodes", sa.Column("idempotency_key", sa.String(length=255), nullable=True)
    )
    op.create_index(
        "uq_episodes_tenant_idempotency_key",
        "episodes",
        ["tenant_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_episodes_tenant_idempotency_key", table_name="episodes")
    op.drop_column("episodes", "idempotency_key")
    op.alter_column(
        "episodes",
        "occurred_at",
        existing_type=sa.DateTime(timezone=True),
        nullable=False,
    )
