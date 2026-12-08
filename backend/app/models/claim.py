import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Claim(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "claims"

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'accepted', 'rejected', 'superseded', 'disputed', 'retracted', 'merged')",
            name="ck_claims_status",
        ),
        CheckConstraint(
            "confidence >= 0 AND confidence <= 1",
            name="ck_claims_confidence",
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to > valid_from",
            name="ck_claims_valid_period",
        ),
        CheckConstraint(
            "(scope IS NULL AND scope_normalization_version IS NULL) OR "
            "(scope IS NOT NULL AND jsonb_typeof(scope) = 'object' AND "
            "scope_normalization_version = 'scope-v1')",
            name="ck_claims_scope_state",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_claims_tenant_id_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subject_entity_id"],
            ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT",
            name="fk_claims_subject_entity_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "object_entity_id"],
            ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT",
            name="fk_claims_object_entity_tenant",
        ),
        Index(
            "ix_claims_tenant_subject_status",
            "tenant_id",
            "subject_entity_id",
            "status",
        ),
        Index(
            "ix_claims_tenant_predicate_status",
            "tenant_id",
            "predicate",
            "status",
        ),
        Index(
            "ix_claims_current",
            "tenant_id",
            "subject_entity_id",
            "predicate",
            postgresql_where="valid_to IS NULL",
        ),
        Index(
            "ix_claims_tenant_scope",
            "scope",
            postgresql_using="gin",
            postgresql_where="scope IS NOT NULL",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    subject_entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    # Original extraction surfaces are retained even when a verified alias is
    # resolved to another canonical entity. Legacy rows remain NULL.
    subject_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    predicate: Mapped[str] = mapped_column(
        String(150),
        nullable=False,
    )

    object_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        nullable=True,
    )

    object_text: Mapped[str | None] = mapped_column(Text, nullable=True)

    object_value: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    object_data: Mapped[str | int | float | bool | None] = mapped_column(
        JSONB,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="pending",
        server_default="pending",
    )

    confidence: Mapped[float | None] = mapped_column(
        Numeric(4, 3),
        nullable=True,
    )

    scope: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )

    scope_normalization_version: Mapped[str | None] = mapped_column(
        String(32), nullable=True
    )

    valid_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    valid_to: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )

    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )

    def __repr__(self) -> str:
        return (
            f"<Claim(id={self.id}, predicate={self.predicate}, status={self.status})>"
        )
