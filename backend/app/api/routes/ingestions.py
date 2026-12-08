import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_tenant, require_tenant_history_writes_enabled
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.ingestion import IngestionCreate, IngestionDetail, IngestionResponse
from app.services.ingestion_service import (
    get_episode,
    get_episode_processing_status,
    ingest_episode,
)

router = APIRouter(prefix="/api/v1/ingestions", tags=["ingestions"])


@router.post(
    "", response_model=IngestionResponse, status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def create_ingestion(
    payload: IngestionCreate,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> IngestionResponse:
    episode, created = ingest_episode(db, tenant, payload)
    return IngestionResponse(
        ingestion_id=episode.id,
        episode_id=episode.id,
        status="queued" if created else get_episode_processing_status(db, tenant, episode),
        created=created,
    )


@router.get("/{ingestion_id}", response_model=IngestionDetail)
def read_ingestion(
    ingestion_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> IngestionDetail:
    episode = get_episode(db, tenant, ingestion_id)
    return IngestionDetail(
        ingestion_id=episode.id,
        episode_id=episode.id,
        status=get_episode_processing_status(db, tenant, episode),
        created=False,
        source_type=episode.source,
        source_ref=episode.external_id,
        content=episode.content,
        occurred_at=episode.occurred_at,
        recorded_at=episode.created_at,
    )
