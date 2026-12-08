import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_tenant, require_roles
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.audit import AuditEventPage
from app.services.audit_service import list_audit_events

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


@router.get("", response_model=AuditEventPage)
def read_audit_events(
    action: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    resource_type: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    resource_id: uuid.UUID | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    _principal=Depends(require_roles("owner", "admin", "reviewer")),
) -> AuditEventPage:
    return list_audit_events(
        db,
        tenant.id,
        action=action,
        resource_type=resource_type,
        resource_id=resource_id,
        limit=limit,
        offset=offset,
    )
