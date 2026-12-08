import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import UUIDPrimaryKeyMixin


class ClaimMergeKey(Base):
    """Persistent serialization key for a complete normalized claim identity."""

    __tablename__ = "claim_merge_keys"

    __table_args__ = (
        CheckConstraint(
            "identity_hash ~ '^[0-9a-f]{64}$'",
            name="ck_claim_merge_keys_hash",
        ),
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="RESTRICT",
            name="fk_claim_merge_keys_tenant",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    identity_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    identity_payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class ClaimMergeOperation(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "claim_merge_operations"

    __table_args__ = (
        CheckConstraint(
            "operation_kind IN ('merge', 'reverse')",
            name="ck_claim_merge_operations_kind",
        ),
        CheckConstraint(
            "status IN ('completed', 'review_required')",
            name="ck_claim_merge_operations_status",
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_claim_merge_operations_request_hash",
        ),
        CheckConstraint(
            "(status = 'completed' AND canonical_claim_id IS NOT NULL) OR "
            "(status = 'review_required' AND canonical_claim_id IS NULL)",
            name="ck_claim_merge_operations_canonical_state",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_claim_merge_operations_tenant_id"
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_claim_merge_operations_idempotency"
        ),
        UniqueConstraint(
            "tenant_id", "parent_operation_id", "operation_kind",
            name="uq_claim_merge_operations_parent_kind",
        ),
        ForeignKeyConstraint(
            ["tenant_id"], ["tenants.id"], ondelete="RESTRICT",
            name="fk_claim_merge_operations_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_merge_operations_canonical_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_operation_id"],
            ["claim_merge_operations.tenant_id", "claim_merge_operations.id"],
            ondelete="RESTRICT", name="fk_claim_merge_operations_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tenant_revision", "operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            ondelete="RESTRICT", name="fk_claim_merge_operations_history_event",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    operation_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    candidate_claim_ids: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    canonical_claim_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    parent_operation_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True))
    identity_hash: Mapped[str | None] = mapped_column(String(64))
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    outcome_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default="now()"
    )
    operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)


class ClaimLineageEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "claim_lineage_events"

    __table_args__ = (
        CheckConstraint(
            "action IN ('merged_into', 'merge_reversed')",
            name="ck_claim_lineage_events_action",
        ),
        CheckConstraint(
            "prior_status IS NULL OR prior_status IN ('pending', 'accepted')",
            name="ck_claim_lineage_events_prior_status",
        ),
        UniqueConstraint(
            "tenant_id", "operation_id", "source_claim_id", "action",
            name="uq_claim_lineage_events_operation_source_action",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_lineage_events_source_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_lineage_events_canonical_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "merge_operation_id"],
            ["claim_merge_operations.tenant_id", "claim_merge_operations.id"],
            ondelete="RESTRICT", name="fk_claim_lineage_events_merge_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tenant_revision", "operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            ondelete="RESTRICT", name="fk_claim_lineage_events_history_event",
        ),
        CheckConstraint("source_claim_id <> canonical_claim_id", name="ck_claim_lineage_no_self_link"),
        Index("ix_claim_lineage_events_source", "tenant_id", "source_claim_id", "tenant_revision"),
        Index("ix_claim_lineage_events_canonical", "tenant_id", "canonical_claim_id", "tenant_revision"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    canonical_claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    merge_operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(24), nullable=False)
    prior_status: Mapped[str | None] = mapped_column(String(20))
    operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ClaimEvidenceAttribution(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "claim_evidence_attributions"

    __table_args__ = (
        CheckConstraint(
            "(system_revision_to IS NULL AND system_valid_to IS NULL) OR "
            "(system_revision_to IS NOT NULL AND system_valid_to IS NOT NULL AND "
            "(system_valid_to, system_revision_to) > (system_valid_from, system_revision_from))",
            name="ck_claim_evidence_attribution_system_period",
        ),
        UniqueConstraint(
            "tenant_id", "evidence_id", "canonical_claim_id", "merge_operation_id",
            name="uq_claim_evidence_attribution_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "canonical_claim_id"], ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_canonical",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id", "source_claim_id"],
            ["evidence.tenant_id", "evidence.id", "evidence.claim_id"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_evidence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "merge_operation_id"],
            ["claim_merge_operations.tenant_id", "claim_merge_operations.id"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_from", "operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_start_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "system_revision_to"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            ondelete="RESTRICT", name="fk_claim_evidence_attribution_end_event",
        ),
        Index(
            "uq_claim_evidence_attribution_current", "tenant_id", "evidence_id", "canonical_claim_id",
            unique=True, postgresql_where="system_revision_to IS NULL",
        ),
        Index(
            "ix_claim_evidence_attribution_asof", "tenant_id", "canonical_claim_id",
            "system_revision_from", "system_revision_to",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    canonical_claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    merge_operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    system_revision_from: Mapped[int] = mapped_column(BigInteger, nullable=False)
    system_revision_to: Mapped[int | None] = mapped_column(BigInteger)
    system_valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    system_valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
