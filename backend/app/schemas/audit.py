import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AuditEventItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    audit_event_id: uuid.UUID = Field(validation_alias="id")
    tenant_revision: int | None
    actor: str
    action: str
    resource_type: str
    resource_id: uuid.UUID | None
    description: str | None
    metadata: dict[str, Any] = Field(validation_alias="event_metadata")
    created_at: datetime


class AuditEventPage(BaseModel):
    items: list[AuditEventItem]
    limit: int
    offset: int
    total: int
