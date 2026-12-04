import uuid

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.episode import Episode
from app.models.tenant import Tenant
from app.schemas.ingestion import IngestionCreate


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
            return existing, False

    episode = Episode(
        tenant_id=tenant.id,
        source=payload.source_type,
        external_id=payload.source_ref,
        idempotency_key=payload.idempotency_key,
        content=payload.content,
        occurred_at=payload.occurred_at,
        metadata_json=payload.metadata,
    )
    db.add(episode)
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
