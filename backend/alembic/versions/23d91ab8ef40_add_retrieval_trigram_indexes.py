"""Add PostgreSQL trigram indexes for bounded lexical retrieval.

Revision ID: 23d91ab8ef40
Revises: b35e887615fe
Create Date: 2026-12-07
"""

from alembic import op

revision = "23d91ab8ef40"
down_revision = "b35e887615fe"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # pg_trgm is a trusted PostgreSQL extension. Keep it installed on downgrade
    # because extensions can be shared by other schemas or applications.
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    _create_index(
        "ix_claims_predicate_trgm",
        "CREATE INDEX CONCURRENTLY ix_claims_predicate_trgm ON claims "
        "USING gin (predicate gin_trgm_ops)",
    )
    _create_index(
        "ix_claims_object_value_trgm",
        "CREATE INDEX CONCURRENTLY ix_claims_object_value_trgm ON claims "
        "USING gin (object_value gin_trgm_ops) WHERE object_value IS NOT NULL",
    )
    _create_index(
        "ix_claims_object_data_trgm",
        "CREATE INDEX CONCURRENTLY ix_claims_object_data_trgm ON claims "
        "USING gin ((CAST(object_data AS varchar)) gin_trgm_ops) "
        "WHERE object_data IS NOT NULL",
    )
    _create_index(
        "ix_entities_normalized_name_trgm",
        "CREATE INDEX CONCURRENTLY ix_entities_normalized_name_trgm ON entities "
        "USING gin (normalized_name gin_trgm_ops)",
    )
    _create_index(
        "ix_evidence_quote_trgm",
        "CREATE INDEX CONCURRENTLY ix_evidence_quote_trgm ON evidence "
        "USING gin (quote gin_trgm_ops) WHERE quote IS NOT NULL",
    )
    _create_index(
        "ix_claim_versions_predicate_trgm",
        "CREATE INDEX CONCURRENTLY ix_claim_versions_predicate_trgm "
        "ON claim_versions USING gin (predicate gin_trgm_ops)",
    )
    _create_index(
        "ix_claim_versions_subject_name_trgm",
        "CREATE INDEX CONCURRENTLY ix_claim_versions_subject_name_trgm "
        "ON claim_versions USING gin (subject_entity_name gin_trgm_ops)",
    )
    _create_index(
        "ix_claim_versions_object_name_trgm",
        "CREATE INDEX CONCURRENTLY ix_claim_versions_object_name_trgm "
        "ON claim_versions USING gin (object_entity_name gin_trgm_ops) "
        "WHERE object_entity_name IS NOT NULL",
    )
    _create_index(
        "ix_claim_versions_object_value_trgm",
        "CREATE INDEX CONCURRENTLY ix_claim_versions_object_value_trgm "
        "ON claim_versions USING gin (object_value gin_trgm_ops) "
        "WHERE object_value IS NOT NULL",
    )
    _create_index(
        "ix_claim_versions_object_data_trgm",
        "CREATE INDEX CONCURRENTLY ix_claim_versions_object_data_trgm "
        "ON claim_versions USING gin ((CAST(object_data AS varchar)) gin_trgm_ops) "
        "WHERE object_data IS NOT NULL",
    )
    _create_index(
        "ix_claims_tenant_normalized_predicate",
        "CREATE INDEX CONCURRENTLY ix_claims_tenant_normalized_predicate "
        "ON claims (tenant_id, lower(regexp_replace(trim(predicate), "
        "'[[:space:]]+', '_', 'g')))",
    )


def downgrade() -> None:
    for name in (
        "ix_claims_tenant_normalized_predicate",
        "ix_claim_versions_object_data_trgm",
        "ix_claim_versions_object_value_trgm",
        "ix_claim_versions_object_name_trgm",
        "ix_claim_versions_subject_name_trgm",
        "ix_claim_versions_predicate_trgm",
        "ix_evidence_quote_trgm",
        "ix_entities_normalized_name_trgm",
        "ix_claims_object_data_trgm",
        "ix_claims_object_value_trgm",
        "ix_claims_predicate_trgm",
    ):
        with op.get_context().autocommit_block():
            op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")


def _create_index(name: str, statement: str) -> None:
    # Removing an invalid leftover first makes a failed concurrent build safely
    # retryable. Alembic records the revision only after all builds complete.
    with op.get_context().autocommit_block():
        op.execute(f"DROP INDEX CONCURRENTLY IF EXISTS {name}")
        op.execute(statement)
