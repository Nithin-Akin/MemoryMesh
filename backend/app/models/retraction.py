import uuid
from datetime import datetime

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
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class ClaimRetraction(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "claim_retractions"

    __table_args__ = (
        CheckConstraint(
            "reason_code IN ('source_correction', 'source_withdrawal', 'extraction_error', "
            "'duplicate_identity_error', 'reviewer_withdrawal')",
            name="ck_claim_retractions_reason",
        ),
        CheckConstraint(
            "request_hash ~ '^[0-9a-f]{64}$'",
            name="ck_claim_retractions_request_hash",
        ),
        UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_claim_retractions_idempotency"
        ),
        UniqueConstraint(
            "tenant_id", "id", "claim_id", name="uq_claim_retractions_tenant_id_claim"
        ),
        Index(
            "ix_claim_retractions_tenant_claim_revision",
            "tenant_id",
            "claim_id",
            "tenant_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT",
            name="fk_claim_retractions_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "prior_claim_version_id", "claim_id"],
            ["claim_versions.tenant_id", "claim_versions.id", "claim_versions.claim_id"],
            ondelete="RESTRICT",
            name="fk_claim_retractions_prior_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tenant_revision", "operation_id"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision", "tenant_history_events.operation_id"],
            ondelete="RESTRICT",
            name="fk_claim_retractions_history_event",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    prior_claim_version_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(255), nullable=False)
    operation_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    tenant_revision: Mapped[int] = mapped_column(BigInteger, nullable=False)
    retracted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ClaimRetractionEvidence(Base):
    __tablename__ = "claim_retraction_evidence"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "retraction_id", "claim_id"],
            ["claim_retractions.tenant_id", "claim_retractions.id", "claim_retractions.claim_id"],
            ondelete="RESTRICT",
            name="fk_claim_retraction_evidence_retraction",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id", "claim_id"],
            ["evidence.tenant_id", "evidence.id", "evidence.claim_id"],
            ondelete="RESTRICT",
            name="fk_claim_retraction_evidence_evidence",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    retraction_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    claim_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    evidence_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
