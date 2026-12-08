import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.extraction import EntityType
from app.schemas.memory import EvidenceDetails, RetrievedClaimDetails


class EntityListItem(BaseModel):
    entity_id: uuid.UUID
    name: str
    entity_type: EntityType
    claim_count: int = Field(ge=0)


class EntityPage(BaseModel):
    items: list[EntityListItem]
    limit: int
    offset: int
    total: int


class EntityDetails(EntityListItem):
    claims: list[RetrievedClaimDetails]
    evidence: list[EvidenceDetails]


class EntityTimelineItem(BaseModel):
    claim_id: uuid.UUID
    claim_version_id: uuid.UUID
    version_no: int
    system_revision_from: int
    system_revision_to: int | None
    system_valid_from: datetime
    system_valid_to: datetime | None
    predicate: str
    object_value: str | None
    object_data: Any | None
    object_entity_id: uuid.UUID | None
    object_entity_name: str | None
    status: Literal[
        "pending", "accepted", "rejected", "superseded", "disputed", "merged", "retracted"
    ]
    valid_from: datetime | None
    valid_to: datetime | None
    scope: dict[str, Any] | None


class EntityTimelinePage(BaseModel):
    entity_id: uuid.UUID
    historical_coverage: Literal["versioned_records_only"] = "versioned_records_only"
    items: list[EntityTimelineItem]
    limit: int
    offset: int
    total: int
