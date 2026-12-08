"""secure tenant history gate trigger

Revision ID: f85e596e0925
Revises: c2d8e4a71f90
"""

from typing import Sequence, Union

from alembic import op

revision: str = "f85e596e0925"
down_revision: Union[str, Sequence[str], None] = "c2d8e4a71f90"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.memorymesh_create_history_cutover_gate()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        BEGIN
            INSERT INTO public.tenant_history_cutovers (tenant_id, status)
            VALUES (NEW.id, 'active')
            ON CONFLICT (tenant_id) DO NOTHING;

            RETURN NEW;
        END
        $$
    """)


def downgrade() -> None:
    op.execute("""
        CREATE OR REPLACE FUNCTION public.memorymesh_create_history_cutover_gate()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            INSERT INTO tenant_history_cutovers (tenant_id, status)
            VALUES (NEW.id, 'active')
            ON CONFLICT (tenant_id) DO NOTHING;

            RETURN NEW;
        END
        $$
    """)
