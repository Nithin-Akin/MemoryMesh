"""enforce normalized entity uniqueness per tenant and type

Revision ID: 7bd1c04f8e2a
Revises: 8c12a4d9e6f1
Create Date: 2026-12-04

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "7bd1c04f8e2a"
down_revision: str | Sequence[str] | None = "8c12a4d9e6f1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    connection = op.get_bind()
    duplicates = connection.execute(
        sa.text(
            "SELECT tenant_id, entity_type, normalized_name, array_agg(id ORDER BY id) "
            "FROM entities GROUP BY tenant_id, entity_type, normalized_name "
            "HAVING count(*) > 1"
        )
    ).all()
    if duplicates:
        raise RuntimeError(
            "Cannot add entity uniqueness index: duplicate tenant/type/normalized_name "
            f"keys exist. Resolve these entity IDs explicitly: {duplicates}"
        )

    op.create_index(
        "uq_entities_tenant_type_normalized_name",
        "entities",
        ["tenant_id", "entity_type", "normalized_name"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_entities_tenant_type_normalized_name", table_name="entities")
