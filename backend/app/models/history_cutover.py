import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class TenantHistoryCutover(Base):
    """Database gate and checkpoint for one tenant's legacy history baseline."""

    __tablename__ = "tenant_history_cutovers"

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'fenced', 'backfilling', 'ready')",
            name="ck_tenant_history_cutovers_status",
        ),
        CheckConstraint(
            "(status = 'active' AND (baseline_revision IS NULL OR ready_at IS NOT NULL)) OR "
            "(status != 'active' AND baseline_revision IS NOT NULL)",
            name="ck_tenant_history_cutovers_revision_state",
        ),
        CheckConstraint(
            "(baseline_revision IS NULL AND baseline_operation_id IS NULL AND "
            "baseline_system_timestamp IS NULL) OR "
            "(baseline_revision IS NOT NULL AND baseline_operation_id IS NOT NULL AND "
            "baseline_system_timestamp IS NOT NULL)",
            name="ck_tenant_history_cutovers_assignment",
        ),
        CheckConstraint(
            "(status IN ('fenced', 'backfilling') AND ready_at IS NULL) OR "
            "status = 'active' OR (status = 'ready' AND ready_at IS NOT NULL)",
            name="ck_tenant_history_cutovers_ready_at",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="RESTRICT"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="active")
    baseline_revision: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    baseline_operation_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    baseline_system_timestamp: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    manifest_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class TenantHistoryBaselineManifest(Base):
    """Stable aggregate inventory and resumable completion marker."""

    __tablename__ = "tenant_history_baseline_manifest"

    __table_args__ = (
        CheckConstraint(
            "aggregate_type IN ('claim', 'conflict', 'decision')",
            name="ck_tenant_history_baseline_manifest_type",
        ),
        CheckConstraint(
            "(processed_at IS NULL AND snapshot_sha256 IS NULL) OR "
            "(processed_at IS NOT NULL AND snapshot_sha256 IS NOT NULL)",
            name="ck_tenant_history_baseline_manifest_processed",
        ),
        CheckConstraint(
            "source_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_history_manifest_source_hash",
        ),
        CheckConstraint(
            "snapshot_sha256 IS NULL OR snapshot_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_history_manifest_snapshot_hash",
        ),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenant_history_cutovers.tenant_id"],
            ondelete="RESTRICT",
            name="fk_tenant_history_baseline_manifest_cutover",
        ),
        Index(
            "ix_tenant_history_baseline_manifest_pending",
            "tenant_id",
            "processed_at",
            "aggregate_type",
            "aggregate_id",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    aggregate_type: Mapped[str] = mapped_column(String(20), primary_key=True)
    aggregate_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    source_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
