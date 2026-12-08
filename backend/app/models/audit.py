
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import UUIDPrimaryKeyMixin


class AuditEvent(UUIDPrimaryKeyMixin, Base):
    __tablename__ = "audit_events"

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            ondelete="CASCADE",
            name="fk_audit_events_tenant",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "tenant_revision"],
            ["tenant_history_events.tenant_id", "tenant_history_events.revision"],
            name="fk_audit_events_tenant_revision",
        ),
        Index(
            "ix_audit_events_tenant_created",
            "tenant_id",
            "created_at",
        ),
        Index(
            "ix_audit_events_tenant_resource",
            "tenant_id",
            "resource_type",
            "resource_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    tenant_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    actor: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="system",
        server_default="system",
    )

    action: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    resource_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    resource_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    event_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
