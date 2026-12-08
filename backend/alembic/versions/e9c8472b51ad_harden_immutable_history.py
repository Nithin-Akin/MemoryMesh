"""Harden immutable history integrity and deletion boundaries.

Revision ID: e9c8472b51ad
Revises: b45d89a16f02
Create Date: 2026-12-06

This migration adds database-level safeguards. It does not backfill legacy
claims or claim that their earlier history is available.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e9c8472b51ad"
down_revision: str | Sequence[str] | None = "b45d89a16f02"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _replace_fk(table: str, name: str, local: list[str], remote: list[str], target: str) -> None:
    op.drop_constraint(name, table, type_="foreignkey")
    op.create_foreign_key(
        name,
        table,
        target,
        local,
        remote,
        ondelete="RESTRICT",
    )


def upgrade() -> None:
    # Restrictive references ensure deleting a parent cannot erase a snapshot
    # or its source attribution through an FK cascade.
    _replace_fk(
        "tenant_history_clocks", "fk_tenant_history_clocks_tenant",
        ["tenant_id"], ["id"], "tenants",
    )
    _replace_fk(
        "tenant_history_events", "fk_tenant_history_events_tenant",
        ["tenant_id"], ["id"], "tenants",
    )
    _replace_fk(
        "claim_versions", "fk_claim_versions_claim",
        ["tenant_id", "claim_id"], ["tenant_id", "id"], "claims",
    )
    _replace_fk(
        "claim_version_evidence", "fk_claim_version_evidence_version",
        ["tenant_id", "claim_version_id", "claim_id"],
        ["tenant_id", "id", "claim_id"], "claim_versions",
    )
    _replace_fk(
        "claim_version_evidence", "fk_claim_version_evidence_evidence",
        ["tenant_id", "evidence_id", "claim_id"],
        ["tenant_id", "id", "claim_id"], "evidence",
    )
    _replace_fk(
        "conflict_case_versions", "fk_conflict_case_versions_case",
        ["tenant_id", "conflict_case_id"], ["tenant_id", "id"], "conflict_cases",
    )
    _replace_fk(
        "memory_decision_versions", "fk_memory_decision_versions_decision",
        ["tenant_id", "decision_id"], ["tenant_id", "id"], "memory_decisions",
    )
    _replace_fk(
        "memory_decision_versions", "fk_memory_decision_versions_conflict",
        ["tenant_id", "conflict_case_id"], ["tenant_id", "id"], "conflict_cases",
    )
    _replace_fk(
        "memory_decision_version_evidence", "fk_memory_decision_version_evidence_version",
        ["tenant_id", "memory_decision_version_id"], ["tenant_id", "id"],
        "memory_decision_versions",
    )
    _replace_fk(
        "memory_decision_version_evidence", "fk_memory_decision_version_evidence_evidence",
        ["tenant_id", "evidence_id"], ["tenant_id", "id"], "evidence",
    )
    _replace_fk(
        "conflict_case_version_claims", "fk_conflict_case_version_claims_version",
        ["tenant_id", "conflict_case_version_id"], ["tenant_id", "id"],
        "conflict_case_versions",
    )
    _replace_fk(
        "conflict_case_version_claims", "fk_conflict_case_version_claims_claim",
        ["tenant_id", "claim_id"], ["tenant_id", "id"], "claims",
    )

    # Snapshot entity type and normalized identity as they existed at this
    # version. The migration intentionally does not infer prior entity states.
    op.add_column("claim_versions", sa.Column("subject_entity_type", sa.Text(), nullable=True))
    op.add_column("claim_versions", sa.Column("subject_normalized_name", sa.Text(), nullable=True))
    op.add_column("claim_versions", sa.Column("object_entity_type", sa.Text(), nullable=True))
    op.add_column("claim_versions", sa.Column("object_normalized_name", sa.Text(), nullable=True))

    # Make conflict-case membership a relational, tenant-scoped invariant.
    op.add_column(
        "conflict_case_version_claims",
        sa.Column("conflict_case_id", sa.Uuid(), nullable=True),
    )
    op.execute(
        """
        UPDATE conflict_case_version_claims AS link
        SET conflict_case_id = version.conflict_case_id
        FROM conflict_case_versions AS version
        WHERE version.tenant_id = link.tenant_id
          AND version.id = link.conflict_case_version_id
        """
    )
    op.alter_column("conflict_case_version_claims", "conflict_case_id", nullable=False)
    op.create_unique_constraint(
        "uq_conflict_case_versions_tenant_id_case",
        "conflict_case_versions",
        ["tenant_id", "id", "conflict_case_id"],
    )
    op.create_foreign_key(
        "fk_conflict_case_version_claims_version_case",
        "conflict_case_version_claims",
        "conflict_case_versions",
        ["tenant_id", "conflict_case_version_id", "conflict_case_id"],
        ["tenant_id", "id", "conflict_case_id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_conflict_case_version_claims_actual_membership",
        "conflict_case_version_claims",
        "conflict_case_claims",
        ["tenant_id", "conflict_case_id", "claim_id"],
        ["tenant_id", "conflict_case_id", "claim_id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        "fk_conflict_case_version_claims_version",
        "conflict_case_version_claims",
        type_="foreignkey",
    )

    # Use a database exclusion constraint for exact revision ranges. btree_gist
    # supplies UUID equality operators; tenant revisions are the authoritative
    # total order even when logical timestamps tie.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
    for table, aggregate in (
        ("claim_versions", "claim_id"),
        ("conflict_case_versions", "conflict_case_id"),
        ("memory_decision_versions", "decision_id"),
    ):
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT ex_{table}_revision_period "
            f"EXCLUDE USING gist (tenant_id WITH =, {aggregate} WITH =, "
            "int8range(system_revision_from, system_revision_to, '[)') WITH &&)"
        )

    op.execute(
        """
        CREATE FUNCTION memorymesh_check_version_sequence()
        RETURNS trigger AS $$
        DECLARE
            aggregate_column text;
            aggregate_identifier uuid;
            version_count bigint;
            current_count bigint;
            sequence_valid boolean;
        BEGIN
            IF TG_TABLE_NAME = 'claim_versions' THEN
                aggregate_column := 'claim_id';
                aggregate_identifier := NEW.claim_id;
            ELSIF TG_TABLE_NAME = 'conflict_case_versions' THEN
                aggregate_column := 'conflict_case_id';
                aggregate_identifier := NEW.conflict_case_id;
            ELSE
                aggregate_column := 'decision_id';
                aggregate_identifier := NEW.decision_id;
            END IF;
            EXECUTE format(
                'SELECT count(*), count(*) FILTER (WHERE system_revision_to IS NULL) '
                'FROM %I WHERE tenant_id = $1 AND %I = $2',
                TG_TABLE_NAME, aggregate_column
            ) INTO version_count, current_count
            USING NEW.tenant_id, aggregate_identifier;
            IF current_count <> 1 THEN
                RAISE EXCEPTION 'a version stream must have exactly one current version';
            END IF;
            EXECUTE format(
                'SELECT COALESCE(bool_and(version_no = ordinal AND '
                '(ordinal = 1 OR (prior_revision_to = system_revision_from '
                'AND prior_timestamp_to = system_valid_from))), false) '
                'FROM (SELECT version_no, system_revision_from, system_valid_from, '
                'row_number() OVER (ORDER BY system_revision_from) AS ordinal, '
                'lag(system_revision_to) OVER (ORDER BY system_revision_from) AS prior_revision_to, '
                'lag(system_valid_to) OVER (ORDER BY system_revision_from) AS prior_timestamp_to '
                'FROM %I WHERE tenant_id = $1 AND %I = $2) AS ordered_versions',
                TG_TABLE_NAME, aggregate_column
            ) INTO sequence_valid USING NEW.tenant_id, aggregate_identifier;
            IF version_count > 0 AND NOT sequence_valid THEN
                RAISE EXCEPTION 'version numbers and half-open boundaries must form one contiguous sequence';
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("claim_versions", "conflict_case_versions", "memory_decision_versions"):
        op.execute(
            f"CREATE CONSTRAINT TRIGGER trg_{table}_sequence "
            f"AFTER INSERT OR UPDATE ON {table} DEFERRABLE INITIALLY DEFERRED "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_check_version_sequence()"
        )

    # Existing row triggers do not permit parent cascades to erase historical
    # rows, and every attribution relation is append-only.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION memorymesh_guard_immutable_version()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'historical version rows cannot be deleted';
            END IF;
            IF (to_jsonb(NEW) - 'system_valid_to' - 'system_revision_to')
               IS DISTINCT FROM
               (to_jsonb(OLD) - 'system_valid_to' - 'system_revision_to') THEN
                RAISE EXCEPTION 'historical version payload is immutable';
            END IF;
            IF OLD.system_revision_to IS NOT NULL
               OR NEW.system_revision_to IS NULL
               OR NEW.system_valid_to IS NULL
               OR NEW.system_revision_to <= OLD.system_revision_from
               OR (NEW.system_valid_to, NEW.system_revision_to)
                  <= (OLD.system_valid_from, OLD.system_revision_from) THEN
                RAISE EXCEPTION 'a version end boundary may be set exactly once to a later system point';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                WHERE event.tenant_id = NEW.tenant_id
                  AND event.revision = NEW.system_revision_to
                  AND event.system_timestamp = NEW.system_valid_to
            ) THEN
                RAISE EXCEPTION 'version end boundary must reference its tenant revision event';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION memorymesh_reject_history_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'historical attribution rows are append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE FUNCTION memorymesh_guard_history_event()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                RAISE EXCEPTION 'tenant history events are append-only';
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_clocks AS clock
                WHERE clock.tenant_id = NEW.tenant_id
                  AND clock.revision = NEW.revision
                  AND clock.effective_system_timestamp = NEW.system_timestamp
            ) THEN
                RAISE EXCEPTION 'history event must match the allocated tenant clock';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_history_events_append_only "
        "BEFORE INSERT OR UPDATE OR DELETE ON tenant_history_events "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_history_event()"
    )
    op.execute(
        """
        CREATE FUNCTION memorymesh_guard_history_clock()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'tenant history clocks cannot be deleted';
            ELSIF TG_OP = 'INSERT' THEN
                IF NEW.revision <> 0 OR NEW.effective_system_timestamp IS NOT NULL THEN
                    RAISE EXCEPTION 'tenant history clocks must start at revision zero';
                END IF;
                RETURN NEW;
            END IF;
            IF NEW.revision <> OLD.revision + 1
               OR NEW.effective_system_timestamp IS NULL
               OR (OLD.effective_system_timestamp IS NOT NULL
                   AND NEW.effective_system_timestamp < OLD.effective_system_timestamp) THEN
                RAISE EXCEPTION 'tenant history clocks may advance once with a nondecreasing timestamp';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER trg_tenant_history_clocks_guard "
        "BEFORE INSERT OR UPDATE OR DELETE ON tenant_history_clocks "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_guard_history_clock()"
    )
    op.execute(
        """
        CREATE FUNCTION memorymesh_check_history_clock_event()
        RETURNS trigger AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM tenant_history_events AS event
                WHERE event.tenant_id = NEW.tenant_id
                  AND event.revision = NEW.revision
                  AND event.system_timestamp = NEW.effective_system_timestamp
            ) THEN
                RAISE EXCEPTION 'allocated tenant revision requires a matching immutable event';
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_tenant_history_clock_event "
        "AFTER UPDATE ON tenant_history_clocks DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_check_history_clock_event()"
    )

    op.execute(
        """
        CREATE FUNCTION memorymesh_check_conflict_version_claims()
        RETURNS trigger AS $$
        DECLARE
            target_tenant uuid;
            target_version uuid;
            stored_ids jsonb;
            linked_ids jsonb;
        BEGIN
            IF TG_TABLE_NAME = 'conflict_case_versions' THEN
                target_tenant := NEW.tenant_id;
                target_version := NEW.id;
                stored_ids := NEW.associated_claim_ids;
            ELSE
                target_tenant := NEW.tenant_id;
                target_version := NEW.conflict_case_version_id;
                SELECT version.associated_claim_ids INTO stored_ids
                FROM conflict_case_versions AS version
                WHERE version.tenant_id = target_tenant
                  AND version.id = target_version;
            END IF;
            SELECT COALESCE(
                jsonb_agg(link.claim_id::text ORDER BY link.claim_id), '[]'::jsonb
            ) INTO linked_ids
            FROM conflict_case_version_claims AS link
            WHERE link.tenant_id = target_tenant
              AND link.conflict_case_version_id = target_version;
            IF stored_ids IS DISTINCT FROM linked_ids THEN
                RAISE EXCEPTION 'conflict snapshot claim IDs must match normalized claim links';
            END IF;
            RETURN NULL;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_conflict_case_versions_claim_links "
        "AFTER INSERT ON conflict_case_versions DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_check_conflict_version_claims()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER trg_conflict_case_version_claims_json "
        "AFTER INSERT ON conflict_case_version_claims DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION memorymesh_check_conflict_version_claims()"
    )

    # Audit events and evidence are source records, not disposable projections.
    op.execute(
        """
        CREATE FUNCTION memorymesh_reject_source_mutation()
        RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'source and audit records are immutable';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("evidence", "audit_events"):
        op.execute(
            f"CREATE TRIGGER trg_{table}_immutable "
            f"BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION memorymesh_reject_source_mutation()"
        )

    # Keep downgrade from reaching the old unconditional a6 downgrade after
    # any revision has been allocated. A clean revision-zero install remains
    # downgradeable; allocated history is never silently dropped.


def downgrade() -> None:
    raise RuntimeError(
        "History hardening is forward-only. Reverting it could remove the "
        "database protections required to preserve allocated history."
    )
