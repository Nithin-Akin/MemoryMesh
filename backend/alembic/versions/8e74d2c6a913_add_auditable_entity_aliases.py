"""Add source text and revisioned, explicitly verified entity aliases.

Revision ID: 8e74d2c6a913
Revises: 6ad0f4e2c817
"""

import sqlalchemy as sa

from alembic import op

revision = "8e74d2c6a913"
down_revision = "6ad0f4e2c817"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("claims", sa.Column("subject_text", sa.Text(), nullable=True))
    op.add_column("claims", sa.Column("object_text", sa.Text(), nullable=True))
    op.add_column("claim_versions", sa.Column("subject_text", sa.Text(), nullable=True))
    op.add_column("claim_versions", sa.Column("object_text", sa.Text(), nullable=True))
    op.create_table(
        "entity_aliases",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("source_entity_id", sa.Uuid(), nullable=True),
        sa.Column("entity_type", sa.String(30), nullable=False),
        sa.Column("alias", sa.String(255), nullable=False),
        sa.Column("normalized_alias", sa.String(255), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("verification_evidence_id", sa.Uuid(), nullable=True),
        sa.Column("verified_by", sa.String(255), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id", name="pk_entity_aliases"),
        sa.UniqueConstraint("tenant_id", "id", name="uq_entity_aliases_tenant_id"),
        sa.UniqueConstraint("tenant_id", "entity_type", "normalized_alias", "entity_id", name="uq_entity_aliases_target"),
        sa.CheckConstraint("status IN ('unverified', 'verified', 'revoked')", name="ck_entity_aliases_status"),
        sa.CheckConstraint("entity_type IN ('person', 'organization', 'place', 'concept', 'other')", name="ck_entity_aliases_type"),
        sa.ForeignKeyConstraint(["tenant_id", "entity_id"], ["entities.tenant_id", "entities.id"], ondelete="RESTRICT", name="fk_entity_aliases_target"),
        sa.ForeignKeyConstraint(["tenant_id", "source_entity_id"], ["entities.tenant_id", "entities.id"], ondelete="RESTRICT", name="fk_entity_aliases_source"),
        sa.ForeignKeyConstraint(["tenant_id", "verification_evidence_id"], ["evidence.tenant_id", "evidence.id"], ondelete="RESTRICT", name="fk_entity_aliases_evidence"),
    )
    op.create_index("ix_entity_alias_lookup", "entity_aliases", ["tenant_id", "entity_type", "normalized_alias", "status"])
    op.create_table(
        "entity_alias_versions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("alias_id", sa.Uuid(), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.Column("source_entity_id", sa.Uuid(), nullable=True),
        sa.Column("entity_type", sa.String(30), nullable=False),
        sa.Column("alias", sa.String(255), nullable=False),
        sa.Column("normalized_alias", sa.String(255), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("verification_evidence_id", sa.Uuid(), nullable=True),
        sa.Column("verified_by", sa.String(255), nullable=True),
        sa.Column("rationale", sa.Text(), nullable=True),
        sa.Column("version_no", sa.Integer(), nullable=False),
        sa.Column("system_revision_from", sa.BigInteger(), nullable=False),
        sa.Column("system_revision_to", sa.BigInteger(), nullable=True),
        sa.Column("system_valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("system_valid_to", sa.DateTime(timezone=True), nullable=True),
        sa.Column("change_operation_id", sa.Uuid(), nullable=False),
        sa.Column("snapshot_hash", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_entity_alias_versions"),
        sa.UniqueConstraint("tenant_id", "alias_id", "version_no", name="uq_entity_alias_versions_number"),
        sa.UniqueConstraint("tenant_id", "alias_id", "system_revision_from", name="uq_entity_alias_versions_revision"),
        sa.CheckConstraint("version_no > 0", name="ck_entity_alias_versions_number"),
        sa.CheckConstraint("system_revision_from > 0 AND (system_revision_to IS NULL OR system_revision_to > system_revision_from)", name="ck_entity_alias_versions_period"),
        sa.CheckConstraint("status IN ('unverified', 'verified', 'revoked')", name="ck_entity_alias_versions_status"),
        sa.CheckConstraint("entity_type IN ('person', 'organization', 'place', 'concept', 'other')", name="ck_entity_alias_versions_type"),
        sa.CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_entity_alias_versions_hash"),
        sa.ForeignKeyConstraint(["tenant_id", "alias_id"], ["entity_aliases.tenant_id", "entity_aliases.id"], ondelete="RESTRICT", name="fk_entity_alias_versions_alias"),
        sa.ForeignKeyConstraint(["tenant_id", "entity_id"], ["entities.tenant_id", "entities.id"], ondelete="RESTRICT", name="fk_entity_alias_versions_target"),
        sa.ForeignKeyConstraint(["tenant_id", "source_entity_id"], ["entities.tenant_id", "entities.id"], ondelete="RESTRICT", name="fk_entity_alias_versions_source"),
        sa.ForeignKeyConstraint(["tenant_id", "verification_evidence_id"], ["evidence.tenant_id", "evidence.id"], ondelete="RESTRICT", name="fk_entity_alias_versions_evidence"),
        sa.ForeignKeyConstraint(["tenant_id", "system_revision_from", "change_operation_id"], ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"], name="fk_entity_alias_versions_start_event"),
        sa.ForeignKeyConstraint(["tenant_id", "system_revision_to"], ["tenant_history_events.tenant_id", "tenant_history_events.revision"], name="fk_entity_alias_versions_end_event"),
    )
    op.create_index("uq_entity_alias_versions_current", "entity_alias_versions", ["tenant_id", "alias_id"], unique=True, postgresql_where=sa.text("system_revision_to IS NULL"))
    op.create_index("ix_entity_alias_versions_asof", "entity_alias_versions", ["tenant_id", "normalized_alias", "system_revision_from", "system_revision_to"])
    op.execute("""
    CREATE FUNCTION memorymesh_check_entity_alias_version_start()
    RETURNS trigger AS $$ BEGIN
      IF NOT EXISTS (SELECT 1 FROM tenant_history_events e
        WHERE e.tenant_id=NEW.tenant_id AND e.revision=NEW.system_revision_from
          AND e.operation_id=NEW.change_operation_id AND e.system_timestamp=NEW.system_valid_from) THEN
        RAISE EXCEPTION 'alias version start must match tenant revision event';
      END IF;
      IF EXISTS (SELECT 1 FROM entity_alias_versions v
        WHERE v.tenant_id=NEW.tenant_id AND v.alias_id=NEW.alias_id
          AND (v.system_revision_to IS NULL OR NEW.system_revision_from < v.system_revision_to)
          AND (NEW.system_revision_to IS NULL OR v.system_revision_from < NEW.system_revision_to)) THEN
        RAISE EXCEPTION 'alias system-time versions cannot overlap';
      END IF;
      RETURN NEW;
    END; $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER trg_entity_alias_versions_immutable BEFORE UPDATE OR DELETE ON entity_alias_versions FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_immutable_version()")
    op.execute("CREATE TRIGGER trg_entity_alias_versions_start_event BEFORE INSERT ON entity_alias_versions FOR EACH ROW EXECUTE FUNCTION memorymesh_check_entity_alias_version_start()")
    op.execute(
        """DO $grant$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'memorymesh_versioned_runtime') THEN
          GRANT SELECT, INSERT, UPDATE ON entity_aliases TO memorymesh_versioned_runtime;
          GRANT SELECT, INSERT, UPDATE ON entity_alias_versions TO memorymesh_versioned_runtime;
        END IF;
        END $grant$"""
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_entity_alias_versions_start_event ON entity_alias_versions")
    op.execute("DROP TRIGGER trg_entity_alias_versions_immutable ON entity_alias_versions")
    op.execute("DROP FUNCTION memorymesh_check_entity_alias_version_start()")
    op.drop_index("ix_entity_alias_versions_asof", table_name="entity_alias_versions")
    op.drop_index("uq_entity_alias_versions_current", table_name="entity_alias_versions")
    op.drop_table("entity_alias_versions")
    op.drop_index("ix_entity_alias_lookup", table_name="entity_aliases")
    op.drop_table("entity_aliases")
    op.drop_column("claim_versions", "object_text")
    op.drop_column("claim_versions", "subject_text")
    op.drop_column("claims", "object_text")
    op.drop_column("claims", "subject_text")
