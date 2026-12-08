import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TenantHistoryClock(Base):
    """Serializes state-changing transactions and assigns tenant revisions."""

    __tablename__ = "tenant_history_clocks"

    __table_args__ = (
        CheckConstraint("revision >= 0", name="ck_tenant_history_clocks_revision"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "tenants.id",
            ondelete="RESTRICT",
            name="fk_tenant_history_clocks_tenant",
        ),
        primary_key=True,
    )
    revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    effective_system_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class TenantHistoryEvent(Base):
    """One append-only ordering record per tenant state-changing transaction."""

    __tablename__ = "tenant_history_events"

    __table_args__ = (
        CheckConstraint("revision > 0", name="ck_tenant_history_events_revision"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="RESTRICT",
            name="fk_tenant_history_events_tenant",
        ),
        UniqueConstraint(
            "tenant_id", "operation_id", name="uq_tenant_history_events_operation"
        ),
        UniqueConstraint(
            "tenant_id",
            "revision",
            "operation_id",
            name="uq_tenant_history_events_revision_operation",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    operation_type: Mapped[str] = mapped_column(String(100), nullable=False)
    system_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class ClaimVersion(Base):
    __tablename__ = "claim_versions"

    __table_args__ = (
        CheckConstraint("version_no > 0", name="ck_claim_versions_version_no"),
        CheckConstraint("system_revision_from > 0", name="ck_claim_versions_start_revision"),
        CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_claim_versions_system_period",
        ),
        CheckConstraint(
            "(valid_from_state = 'known' AND valid_from IS NOT NULL) OR "
            "(valid_from_state IN ('unknown', 'unbounded') AND valid_from IS NULL)",
            name="ck_claim_versions_valid_from_state",
        ),
        CheckConstraint(
            "(valid_to_state = 'known' AND valid_to IS NOT NULL) OR "
            "(valid_to_state IN ('unknown', 'unbounded') AND valid_to IS NULL)",
            name="ck_claim_versions_valid_to_state",
        ),
        CheckConstraint(
            "valid_from_state != 'known' OR valid_to_state != 'known' OR "
            "valid_to > valid_from",
            name="ck_claim_versions_valid_period",
        ),
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'merged', 'retracted')",
            name="ck_claim_versions_status",
        ),
        CheckConstraint(
            "(scope IS NULL AND scope_normalization_version IS NULL) OR "
            "(scope IS NOT NULL AND jsonb_typeof(scope) = 'object' AND "
            "scope_normalization_version = 'scope-v1')",
            name="ck_claim_versions_scope_state",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_claim_versions_confidence",
        ),
        CheckConstraint(
            "snapshot_hash ~ '^[0-9a-f]{64}$'",
            name="ck_claim_versions_snapshot_hash",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_claim_versions_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "id", "claim_id", name="uq_claim_versions_tenant_id_claim"
        ),
        UniqueConstraint(
            "tenant_id", "claim_id", "version_no", name="uq_claim_versions_number"
        ),
        UniqueConstraint(
            "tenant_id", "claim_id", "system_revision_from", name="uq_claim_versions_claim_revision"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT",
            name="fk_claim_versions_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_entity_id"],
            ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT",
            name="fk_claim_versions_subject_entity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "object_entity_id"],
            ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT",
            name="fk_claim_versions_object_entity",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            [
                "tenant_history_events.tenant_id",
                "tenant_history_events.revision",
                "tenant_history_events.operation_id",
            ],
            name="fk_claim_versions_start_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_claim_versions_end_event",
        ),
        Index(
            "uq_claim_versions_current",
            "tenant_id",
            "claim_id",
            unique=True,
            postgresql_where="system_revision_to IS NULL",
        ),
        Index(
            "ix_claim_versions_asof",
            "tenant_id",
            "claim_id",
            "system_revision_from",
            "system_revision_to",
        ),
        Index(
            "ix_claim_versions_subject_predicate_status",
            "tenant_id",
            "subject_entity_id",
            "predicate",
            "status",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    claim_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_no: Mapped[int] = mapped_column(nullable=False)
    system_revision_from: Mapped[int] = mapped_column(BigInteger, nullable=False)
    system_revision_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    system_valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    system_valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    subject_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject_entity_name: Mapped[str] = mapped_column(Text, nullable=False)
    subject_entity_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    subject_normalized_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    predicate: Mapped[str] = mapped_column(String(150), nullable=False)
    object_entity_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    object_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_entity_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_entity_type: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_normalized_name: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    object_data: Mapped[Any | None] = mapped_column(JSONB, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3), nullable=True)
    valid_from_state: Mapped[str] = mapped_column(String(12), nullable=False)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to_state: Mapped[str] = mapped_column(String(12), nullable=False)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    scope: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    scope_normalization_version: Mapped[str | None] = mapped_column(String(20), nullable=True)


class ClaimVersionEvidence(Base):
    __tablename__ = "claim_version_evidence"

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "claim_version_id", "evidence_id", name="uq_claim_version_evidence"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_version_id", "claim_id"],
            ["claim_versions.tenant_id", "claim_versions.id", "claim_versions.claim_id"],
            ondelete="RESTRICT",
            name="fk_claim_version_evidence_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id", "claim_id"],
            ["evidence.tenant_id", "evidence.id", "evidence.claim_id"],
            ondelete="RESTRICT",
            name="fk_claim_version_evidence_evidence",
        ),
        Index("ix_claim_version_evidence_version", "tenant_id", "claim_version_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    claim_version_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    claim_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(nullable=False)


class ConflictCaseVersion(Base):
    __tablename__ = "conflict_case_versions"

    __table_args__ = (
        CheckConstraint("version_no > 0", name="ck_conflict_case_versions_version_no"),
        CheckConstraint("system_revision_from > 0", name="ck_conflict_case_versions_start_revision"),
        CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_conflict_case_versions_system_period",
        ),
        CheckConstraint(
            "status IN ('open', 'under_review', 'resolved', 'dismissed')",
            name="ck_conflict_case_versions_status",
        ),
        CheckConstraint("severity IN ('low', 'medium', 'high')", name="ck_conflict_case_versions_severity"),
        CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_conflict_case_versions_snapshot_hash"),
        UniqueConstraint("tenant_id", "id", name="uq_conflict_case_versions_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "id", "conflict_case_id",
            name="uq_conflict_case_versions_tenant_id_case",
        ),
        UniqueConstraint("tenant_id", "conflict_case_id", "version_no", name="uq_conflict_case_versions_number"),
        UniqueConstraint("tenant_id", "conflict_case_id", "system_revision_from", name="uq_conflict_case_versions_case_revision"),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id"],
            ["conflict_cases.tenant_id", "conflict_cases.id"],
            ondelete="RESTRICT",
            name="fk_conflict_case_versions_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            name="fk_conflict_case_versions_start_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_conflict_case_versions_end_event",
        ),
        Index(
            "uq_conflict_case_versions_current",
            "tenant_id",
            "conflict_case_id",
            unique=True,
            postgresql_where="system_revision_to IS NULL",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    conflict_case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_no: Mapped[int] = mapped_column(nullable=False)
    system_revision_from: Mapped[int] = mapped_column(BigInteger, nullable=False)
    system_revision_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    system_valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    system_valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    conflict_type: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    associated_claim_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ConflictCaseVersionClaim(Base):
    __tablename__ = "conflict_case_version_claims"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_version_id", "conflict_case_id"],
            [
                "conflict_case_versions.tenant_id",
                "conflict_case_versions.id",
                "conflict_case_versions.conflict_case_id",
            ],
            ondelete="RESTRICT",
            name="fk_conflict_case_version_claims_version_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id", "claim_id"],
            [
                "conflict_case_claims.tenant_id",
                "conflict_case_claims.conflict_case_id",
                "conflict_case_claims.claim_id",
            ],
            ondelete="RESTRICT",
            name="fk_conflict_case_version_claims_actual_membership",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT",
            name="fk_conflict_case_version_claims_claim",
        ),
        Index("ix_conflict_case_version_claims_claim", "tenant_id", "claim_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    conflict_case_version_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    conflict_case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    claim_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)


class MemoryDecisionVersion(Base):
    __tablename__ = "memory_decision_versions"

    __table_args__ = (
        CheckConstraint("version_no > 0", name="ck_memory_decision_versions_version_no"),
        CheckConstraint("system_revision_from > 0", name="ck_memory_decision_versions_start_revision"),
        CheckConstraint(
            "(system_valid_to IS NULL AND system_revision_to IS NULL) OR "
            "(system_valid_to IS NOT NULL AND system_revision_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > "
            "(system_valid_from, system_revision_from))",
            name="ck_memory_decision_versions_system_period",
        ),
        CheckConstraint("snapshot_hash ~ '^[0-9a-f]{64}$'", name="ck_memory_decision_versions_snapshot_hash"),
        CheckConstraint(
            "decision_type IN ('accept', 'reject', 'supersede', 'defer', 'dismiss')",
            name="ck_memory_decision_versions_decision_type",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_memory_decision_versions_confidence",
        ),
        CheckConstraint(
            "(decision_type IN ('accept', 'reject', 'supersede') "
            "AND selected_claim_id IS NOT NULL) OR "
            "(decision_type IN ('defer', 'dismiss') AND selected_claim_id IS NULL)",
            name="ck_memory_decision_versions_selected_claim",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_memory_decision_versions_tenant_id_id"),
        UniqueConstraint("tenant_id", "decision_id", "version_no", name="uq_memory_decision_versions_number"),
        UniqueConstraint("tenant_id", "decision_id", "system_revision_from", name="uq_memory_decision_versions_decision_revision"),
        ForeignKeyConstraint(
            ["tenant_id", "decision_id"],
            ["memory_decisions.tenant_id", "memory_decisions.id"],
            ondelete="RESTRICT",
            name="fk_memory_decision_versions_decision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id"],
            ["conflict_cases.tenant_id", "conflict_cases.id"],
            ondelete="RESTRICT",
            name="fk_memory_decision_versions_conflict",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "selected_claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT",
            name="fk_memory_decision_versions_selected_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id", "selected_claim_id"],
            [
                "conflict_case_claims.tenant_id",
                "conflict_case_claims.conflict_case_id",
                "conflict_case_claims.claim_id",
            ],
            name="fk_memory_decision_versions_selected_case_claim",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "change_operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            name="fk_memory_decision_versions_start_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_memory_decision_versions_end_event",
        ),
        Index(
            "uq_memory_decision_versions_current",
            "tenant_id",
            "decision_id",
            unique=True,
            postgresql_where="system_revision_to IS NULL",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    decision_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    version_no: Mapped[int] = mapped_column(nullable=False)
    system_revision_from: Mapped[int] = mapped_column(BigInteger, nullable=False)
    system_revision_to: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    system_valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    system_valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    conflict_case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    selected_claim_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    decision_type: Mapped[str] = mapped_column(String(20), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    decision_method: Mapped[str] = mapped_column(String(50), nullable=False)
    decided_by: Mapped[str] = mapped_column(String(100), nullable=False)
    confidence: Mapped[float | None] = mapped_column(Numeric(4, 3), nullable=True)
    decision_metadata: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class MemoryDecisionVersionEvidence(Base):
    __tablename__ = "memory_decision_version_evidence"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "memory_decision_version_id"],
            ["memory_decision_versions.tenant_id", "memory_decision_versions.id"],
            ondelete="RESTRICT",
            name="fk_memory_decision_version_evidence_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            ondelete="RESTRICT",
            name="fk_memory_decision_version_evidence_evidence",
        ),
        Index("ix_memory_decision_version_evidence_version", "tenant_id", "memory_decision_version_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    memory_decision_version_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    evidence_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
