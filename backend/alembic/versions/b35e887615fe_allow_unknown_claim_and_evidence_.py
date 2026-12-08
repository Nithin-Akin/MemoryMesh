"""allow unknown claim and evidence confidence

Revision ID: b35e887615fe
Revises: a91f7c2d6e40
Create Date: 2026-12-06 18:02:05.234159
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "b35e887615fe"
down_revision: Union[str, Sequence[str], None] = "a91f7c2d6e40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Unknown confidence must remain NULL rather than silently becoming 0.5.
    op.alter_column(
        "claims",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=False,
        existing_server_default=sa.text("0.5"),
        nullable=True,
        server_default=None,
    )

    op.alter_column(
        "evidence",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=False,
        existing_server_default=sa.text("0.5"),
        nullable=True,
        server_default=None,
    )

    op.alter_column(
        "claim_versions",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=False,
        nullable=True,
    )


def downgrade() -> None:
    # Never manufacture confidence values to make a downgrade succeed.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM claims WHERE confidence IS NULL)
               OR EXISTS (SELECT 1 FROM evidence WHERE confidence IS NULL)
               OR EXISTS (SELECT 1 FROM claim_versions WHERE confidence IS NULL)
            THEN
                RAISE EXCEPTION
                    'Cannot downgrade confidence nullability: NULL values exist';
            END IF;
        END $$;
        """
    )

    op.alter_column(
        "claim_versions",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=True,
        nullable=False,
    )

    op.alter_column(
        "evidence",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=True,
        existing_server_default=None,
        nullable=False,
        server_default=sa.text("0.5"),
    )

    op.alter_column(
        "claims",
        "confidence",
        existing_type=sa.Numeric(4, 3),
        existing_nullable=True,
        existing_server_default=None,
        nullable=False,
        server_default=sa.text("0.5"),
    )
