"""Add explicit nullable scope to claims.

Revision ID: 2a7c5b4e91d0
Revises: f3128a6c9d41
Create Date: 2026-12-06

Legacy rows remain NULL (unknown); no scope is inferred during backfill.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "2a7c5b4e91d0"
down_revision: str | Sequence[str] | None = "f3128a6c9d41"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "claims",
        sa.Column("scope", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "claims", sa.Column("scope_normalization_version", sa.String(32), nullable=True)
    )
    op.create_check_constraint(
        "ck_claims_scope_state",
        "claims",
        "(scope IS NULL AND scope_normalization_version IS NULL) OR "
        "(scope IS NOT NULL AND jsonb_typeof(scope) = 'object' AND "
        "scope_normalization_version = 'scope-v1')",
    )
    op.drop_constraint(
        "ck_claim_versions_scope_object", "claim_versions", type_="check"
    )
    op.create_check_constraint(
        "ck_claim_versions_scope_state",
        "claim_versions",
        "(scope IS NULL AND scope_normalization_version IS NULL) OR "
        "(scope IS NOT NULL AND jsonb_typeof(scope) = 'object' AND "
        "scope_normalization_version = 'scope-v1')",
    )
    op.create_index(
        "ix_claims_tenant_scope",
        "claims",
        ["scope"],
        postgresql_using="gin",
        postgresql_where=sa.text("scope IS NOT NULL"),
    )


def downgrade() -> None:
    raise RuntimeError("Claim scope is forward-only; its values are part of claim state.")
