import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class MemoryDecision(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "memory_decisions"

    __table_args__ = (
        CheckConstraint(
            "decision_type IN ('accept', 'reject', 'supersede', 'defer', 'dismiss')",
            name="ck_memory_decisions_type",
        ),
        CheckConstraint(
            "(decision_type IN ('accept', 'reject', 'supersede') "
            "AND selected_claim_id IS NOT NULL) OR "
            "(decision_type IN ('defer', 'dismiss') AND selected_claim_id IS NULL)",
            name="ck_memory_decisions_selected_claim_required",
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_memory_decisions_confidence",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_memory_decisions_tenant_id_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "conflict_case_id",
            "idempotency_key",
            name="uq_memory_decisions_tenant_case_idempotency",
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="CASCADE",
            name="fk_memory_decisions_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id"],
            ["conflict_cases.tenant_id", "conflict_cases.id"],
            ondelete="CASCADE",
            name="fk_memory_decisions_conflict",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "selected_claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="RESTRICT",
            name="fk_memory_decisions_selected_claim",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conflict_case_id", "selected_claim_id"],
            [
                "conflict_case_claims.tenant_id",
                "conflict_case_claims.conflict_case_id",
                "conflict_case_claims.claim_id",
            ],
            name="fk_memory_decisions_selected_case_claim",
            deferrable=True,
            initially="DEFERRED",
        ),
        Index(
            "ix_memory_decisions_tenant_conflict",
            "tenant_id",
            "conflict_case_id",
        ),
        Index(
            "ix_memory_decisions_tenant_created",
            "tenant_id",
            "created_at",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    conflict_case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    selected_claim_id: Mapped[uuid.UUID | None] = mapped_column(
        nullable=True,
    )

    decision_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    idempotency_key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    rationale: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )

    decision_method: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
    )

    decided_by: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="system",
        server_default="system",
    )

    confidence: Mapped[float | None] = mapped_column(nullable=True)

    decision_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
