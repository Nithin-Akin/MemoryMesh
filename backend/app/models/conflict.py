
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Column,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class ConflictCase(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "conflict_cases"

    __table_args__ = (
        CheckConstraint(
            "status IN ('open', 'under_review', 'resolved', 'dismissed')",
            name="ck_conflict_cases_status",
        ),
        CheckConstraint(
            "severity IN ('low', 'medium', 'high')",
            name="ck_conflict_cases_severity",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_conflict_cases_tenant_id_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="CASCADE",
            name="fk_conflict_cases_tenant",
        ),
        Index(
            "ix_conflict_cases_tenant_status",
            "tenant_id",
            "status",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    conflict_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="open",
        server_default="open",
    )

    severity: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="medium",
        server_default="medium",
    )

    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
    )


conflict_case_claims = Table(
    "conflict_case_claims",
    Base.metadata,
    Column("tenant_id", Uuid(as_uuid=True), primary_key=True),
    Column("conflict_case_id", Uuid(as_uuid=True), primary_key=True),
    Column("claim_id", Uuid(as_uuid=True), primary_key=True),
    ForeignKeyConstraint(
        ["tenant_id", "conflict_case_id"],
        ["conflict_cases.tenant_id", "conflict_cases.id"],
        ondelete="CASCADE",
        name="fk_conflict_claims_case",
    ),
    ForeignKeyConstraint(
        ["tenant_id", "claim_id"],
        ["claims.tenant_id", "claims.id"],
        ondelete="CASCADE",
        name="fk_conflict_claims_claim",
    ),
    Index(
        "ix_conflict_case_claims_tenant_claim",
        "tenant_id",
        "claim_id",
    ),
)
