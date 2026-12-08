import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Evidence(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "evidence"

    __table_args__ = (
        CheckConstraint(
            "evidence_type IN ('supporting', 'contradicting', 'contextual')",
            name="ck_evidence_type",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_evidence_confidence",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_evidence_tenant_id_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            "claim_id",
            name="uq_evidence_tenant_id_claim_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "claim_id"],
            ["claims.tenant_id", "claims.id"],
            ondelete="CASCADE",
            name="fk_evidence_claim_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "episode_id"],
            ["episodes.tenant_id", "episodes.id"],
            ondelete="CASCADE",
            name="fk_evidence_episode_tenant",
        ),
        Index(
            "ix_evidence_tenant_claim",
            "tenant_id",
            "claim_id",
        ),
        Index(
            "ix_evidence_tenant_episode",
            "tenant_id",
            "episode_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False,
    )

    claim_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False,
    )

    episode_id: Mapped[uuid.UUID] = mapped_column(
        nullable=False,
    )

    evidence_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )

    quote: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    confidence: Mapped[float | None] = mapped_column(
        Numeric(4, 3),
        nullable=True,
    )

    extraction_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    def __repr__(self) -> str:
        return (
            f"<Evidence(id={self.id}, claim_id={self.claim_id}, "
            f"type={self.evidence_type})>"
        )
