import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.schemas.audit import AuditEventItem, AuditEventPage


def list_audit_events(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    action: str | None = None,
    resource_type: str | None = None,
    resource_id: uuid.UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> AuditEventPage:
    filters = [AuditEvent.tenant_id == tenant_id]
    if action is not None:
        filters.append(AuditEvent.action == action)
    if resource_type is not None:
        filters.append(AuditEvent.resource_type == resource_type)
    if resource_id is not None:
        filters.append(AuditEvent.resource_id == resource_id)

    total = db.scalar(select(func.count(AuditEvent.id)).where(*filters)) or 0
    rows = db.scalars(
        select(AuditEvent)
        .where(*filters)
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()
    return AuditEventPage(
        items=[AuditEventItem.model_validate(row) for row in rows],
        limit=limit,
        offset=offset,
        total=total,
    )
