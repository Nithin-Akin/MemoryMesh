"""Add durable leases and failure details to outbox events.

Revision ID: 8c4e1d7a6b20
Revises: 64ef132b987a
Create Date: 2026-12-06
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "8c4e1d7a6b20"
down_revision: str | Sequence[str] | None = "64ef132b987a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("outbox_events", sa.Column("lease_owner", sa.String(200)))
    op.add_column(
        "outbox_events", sa.Column("lease_expires_at", sa.DateTime(timezone=True))
    )
    op.add_column("outbox_events", sa.Column("last_error", sa.Text()))

    # A process may have stopped while an old event was marked processing.
    # Return those rows to the retry queue rather than assigning a fabricated lease.
    op.execute(
        "UPDATE outbox_events SET status = 'pending' WHERE status = 'processing'"
    )
    op.create_check_constraint(
        "ck_outbox_events_lease_state",
        "outbox_events",
        "(status = 'processing' AND lease_owner IS NOT NULL AND "
        "lease_expires_at IS NOT NULL) OR "
        "(status != 'processing' AND lease_owner IS NULL AND "
        "lease_expires_at IS NULL)",
    )
    op.create_index(
        "ix_outbox_events_processing_lease",
        "outbox_events",
        ["lease_expires_at", "created_at"],
        postgresql_where=sa.text("status = 'processing'"),
    )


def downgrade() -> None:
    raise RuntimeError("Outbox delivery state is forward-only and must not be discarded.")
