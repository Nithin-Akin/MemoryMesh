import uuid
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class Entity(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "entities"

    __table_args__ = (
        CheckConstraint(
            "entity_type IN ('person', 'organization', 'place', 'concept', 'other')",
            name="ck_entities_entity_type",
        ),
        UniqueConstraint(
            "tenant_id",
            "id",
            name="uq_entities_tenant_id_id",
        ),
        Index(
            "ix_entities_tenant_name",
            "tenant_id",
            "normalized_name",
        ),
        Index(
            "ix_entities_tenant_type",
            "tenant_id",
            "entity_type",
        ),
        Index(
            "uq_entities_tenant_type_normalized_name",
            "tenant_id",
            "entity_type",
            "normalized_name",
            unique=True,
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    normalized_name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
    )

    entity_type: Mapped[str] = mapped_column(
        String(30),
        nullable=False,
    )

    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
    )

    metadata_json: Mapped[dict[str, Any]] = mapped_column(
        "metadata",
        JSONB,
        nullable=False,
        default=dict,
    )

    def __repr__(self) -> str:
        return f"<Entity(id={self.id}, name={self.name})>"


class EntityAlias(Base):
    """Tenant-scoped alias projection; only verified aliases resolve."""

    __tablename__ = "entity_aliases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_entity_aliases_tenant_id"),
        UniqueConstraint(
            "tenant_id", "entity_type", "normalized_alias", "entity_id",
            name="uq_entity_aliases_target",
        ),
        CheckConstraint(
            "status IN ('unverified', 'verified', 'revoked')",
            name="ck_entity_aliases_status",
        ),
        CheckConstraint(
            "entity_type IN ('person', 'organization', 'place', 'concept', 'other')",
            name="ck_entity_aliases_type",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "entity_id"], ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT", name="fk_entity_aliases_target",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_entity_id"], ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT", name="fk_entity_aliases_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "verification_evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            ondelete="RESTRICT", name="fk_entity_aliases_evidence",
        ),
        Index("ix_entity_alias_lookup", "tenant_id", "entity_type", "normalized_alias", "status"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_entity_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)
    alias: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_alias: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="unverified")
    verification_evidence_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)


class EntityAliasVersion(Base):
    """Immutable alias state at a tenant revision."""

    __tablename__ = "entity_alias_versions"
    __table_args__ = (
        CheckConstraint("version_no > 0", name="ck_entity_alias_versions_number"),
        CheckConstraint("system_revision_from > 0", name="ck_entity_alias_versions_start"),
        CheckConstraint(
            "system_revision_to IS NULL OR system_revision_to > system_revision_from",
            name="ck_entity_alias_versions_period",
        ),
        CheckConstraint(
            "status IN ('unverified', 'verified', 'revoked')",
            name="ck_entity_alias_versions_status",
        ),
        CheckConstraint(
            "entity_type IN ('person', 'organization', 'place', 'concept', 'other')",
            name="ck_entity_alias_versions_type",
        ),
        UniqueConstraint("tenant_id", "alias_id", "version_no", name="uq_entity_alias_versions_number"),
        UniqueConstraint("tenant_id", "alias_id", "system_revision_from", name="uq_entity_alias_versions_revision"),
        ForeignKeyConstraint(
            ["tenant_id", "alias_id"], ["entity_aliases.tenant_id", "entity_aliases.id"],
            ondelete="RESTRICT", name="fk_entity_alias_versions_alias",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "entity_id"], ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT", name="fk_entity_alias_versions_target",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_entity_id"], ["entities.tenant_id", "entities.id"],
            ondelete="RESTRICT", name="fk_entity_alias_versions_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "verification_evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            ondelete="RESTRICT", name="fk_entity_alias_versions_evidence",
        ),
        Index("uq_entity_alias_versions_current", "tenant_id", "alias_id", unique=True, postgresql_where="system_revision_to IS NULL"),
        Index("ix_entity_alias_versions_asof", "tenant_id", "normalized_alias", "system_revision_from", "system_revision_to"),
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    alias_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_entity_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)
    alias: Mapped[str] = mapped_column(String(255), nullable=False)
    normalized_alias: Mapped[str] = mapped_column(String(255), nullable=False)
    status: Mapped[str] = mapped_column(String(12), nullable=False)
    verification_evidence_id: Mapped[uuid.UUID | None] = mapped_column(nullable=True)
    verified_by: Mapped[str | None] = mapped_column(String(255), nullable=True)
    rationale: Mapped[str | None] = mapped_column(Text, nullable=True)
    version_no: Mapped[int] = mapped_column(nullable=False)
    system_revision_from: Mapped[int] = mapped_column(nullable=False)
    system_revision_to: Mapped[int | None] = mapped_column(nullable=True)
    system_valid_from: Mapped[Any] = mapped_column(DateTime(timezone=True), nullable=False)
    system_valid_to: Mapped[Any | None] = mapped_column(DateTime(timezone=True), nullable=True)
    change_operation_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    snapshot_hash: Mapped[str] = mapped_column(String(64), nullable=False)
