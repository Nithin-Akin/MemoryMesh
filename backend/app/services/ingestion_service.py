import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.episode import Episode
from app.models.outbox import OutboxEvent
from app.models.tenant import Tenant
from app.schemas.ingestion import IngestionCreate
from app.services.tenant_history import allocate_tenant_revision


def ingest_episode(
    db: Session, tenant: Tenant, payload: IngestionCreate
) -> tuple[Episode, bool]:
    if payload.idempotency_key:
        existing = db.scalar(
            select(Episode).where(
                Episode.tenant_id == tenant.id,
                Episode.idempotency_key == payload.idempotency_key,
            )
        )
        if existing is not None:
            _ensure_same_request(existing, payload)
            allocate_tenant_revision(db, tenant.id, "episode_ingested")
            db.commit()
            return existing, False

    if not db.in_transaction():
        db.begin()
    assignment = allocate_tenant_revision(db, tenant.id, "episode_ingested")

    episode = Episode(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        source=payload.source_type,
        external_id=payload.source_ref,
        idempotency_key=payload.idempotency_key,
        content=payload.content,
        occurred_at=payload.occurred_at,
        metadata_json=payload.metadata,
    )
    db.add(episode)
    db.add(
        AuditEvent(
            tenant_id=tenant.id,
            tenant_revision=assignment.revision,
            actor="system",
            action="episode_ingested",
            resource_type="episode",
            resource_id=episode.id,
            description="Source episode ingested",
            event_metadata={
                "tenant_revision": assignment.revision,
                "system_timestamp": assignment.system_timestamp.isoformat(),
                "operation_id": str(assignment.operation_id),
            },
        )
    )
    db.add(
        OutboxEvent(
            tenant_id=tenant.id,
            event_type="extract_episode",
            aggregate_type="episode",
            aggregate_id=episode.id,
            payload={"episode_id": str(episode.id)},
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        if payload.idempotency_key:
            existing = db.scalar(
                select(Episode).where(
                    Episode.tenant_id == tenant.id,
                    Episode.idempotency_key == payload.idempotency_key,
                )
            )
            if existing is not None:
                _ensure_same_request(existing, payload)
                allocate_tenant_revision(db, tenant.id, "episode_ingested")
                db.commit()
                return existing, False
        raise
    db.refresh(episode)
    return episode, True


def get_episode(db: Session, tenant: Tenant, episode_id: uuid.UUID) -> Episode:
    episode = db.scalar(
        select(Episode).where(
            Episode.id == episode_id,
            Episode.tenant_id == tenant.id,
        )
    )
    if episode is None:
        raise HTTPException(status_code=404, detail="Ingestion not found")
    return episode


def get_episode_processing_status(
    db: Session, tenant: Tenant, episode: Episode
) -> str:
    """Report persisted extraction state without exposing another tenant's jobs."""
    completed = db.scalar(
        select(AuditEvent.id).where(
            AuditEvent.tenant_id == tenant.id,
            AuditEvent.resource_type == "episode",
            AuditEvent.resource_id == episode.id,
            AuditEvent.action == "episode_extraction_completed",
        )
    )
    if completed is not None:
        return "completed"
    event = db.scalar(
        select(OutboxEvent)
        .where(
            OutboxEvent.tenant_id == tenant.id,
            OutboxEvent.aggregate_type == "episode",
            OutboxEvent.aggregate_id == episode.id,
            OutboxEvent.event_type == "extract_episode",
        )
        .order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
    )
    if event is None:
        return "received"
    return {
        "pending": "queued",
        "processing": "processing",
        "processed": "completed",
        "failed": "failed",
    }[event.status]


def _ensure_same_request(episode: Episode, payload: IngestionCreate) -> None:
    same_request = (
        episode.content == payload.content
        and episode.source == payload.source_type
        and episode.external_id == payload.source_ref
        and episode.occurred_at == payload.occurred_at
        and episode.metadata_json == payload.metadata
    )
    if not same_request:
        raise HTTPException(
            status_code=409,
            detail="Idempotency key was already used for a different ingestion",
        )
