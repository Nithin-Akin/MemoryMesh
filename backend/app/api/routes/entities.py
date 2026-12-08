import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_tenant, require_tenant_history_reads_enabled
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.entities import EntityDetails, EntityPage, EntityTimelinePage
from app.services.entity_service import get_entity, get_entity_timeline, list_entities
from app.services.extraction_service import normalize_entity_name

router = APIRouter(prefix="/api/v1/entities", tags=["entities"])


@router.get("", response_model=EntityPage)
def read_entities(
    name: Annotated[str | None, Query(min_length=1, max_length=255)] = None,
    entity_type: Annotated[str | None, Query(min_length=1, max_length=30)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> EntityPage:
    return list_entities(
        db,
        tenant.id,
        entity_type=entity_type,
        normalized_name=(normalize_entity_name(name) if name is not None else None),
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{entity_id}/timeline",
    response_model=EntityTimelinePage,
    dependencies=[Depends(require_tenant_history_reads_enabled)],
)
def read_entity_timeline(
    entity_id: uuid.UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> EntityTimelinePage:
    result = get_entity_timeline(
        db, tenant.id, entity_id, limit=limit, offset=offset
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Entity not found")
    return result


@router.get("/{entity_id}", response_model=EntityDetails)
def read_entity(
    entity_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> EntityDetails:
    result = get_entity(db, tenant.id, entity_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Entity not found")
    return result
