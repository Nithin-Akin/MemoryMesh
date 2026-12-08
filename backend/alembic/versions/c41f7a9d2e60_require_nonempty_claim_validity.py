"""require nonempty claim validity intervals

Revision ID: c41f7a9d2e60
Revises: 7bd1c04f8e2a
Create Date: 2026-12-05

"""

from collections.abc import Sequence

from alembic import op

revision: str = "c41f7a9d2e60"
down_revision: str | Sequence[str] | None = "7bd1c04f8e2a"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("ck_claims_valid_period", "claims", type_="check")
    op.create_check_constraint(
        "ck_claims_valid_period",
        "claims",
        "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from",
    )


def downgrade() -> None:
    op.drop_constraint("ck_claims_valid_period", "claims", type_="check")
    op.create_check_constraint(
        "ck_claims_valid_period",
        "claims",
        "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
    )
