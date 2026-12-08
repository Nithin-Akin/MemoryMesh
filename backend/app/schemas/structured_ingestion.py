import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.extraction import ExtractedClaim


class StructuredMemoryIngestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=100_000)
    claims: list[ExtractedClaim] = Field(min_length=1, max_length=100)
    source_type: str = Field(default="structured_claims", min_length=1, max_length=50)
    source_ref: str | None = Field(default=None, max_length=255)
    occurred_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str = Field(min_length=1, max_length=255)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must contain non-whitespace text")
        return value

    @field_validator("occurred_at")
    @classmethod
    def timestamp_must_be_timezone_aware(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("occurred_at must include a UTC offset")
        return value


class StructuredMemoryIngestionResponse(BaseModel):
    ingestion_id: uuid.UUID
    episode_id: uuid.UUID
    claim_ids: list[uuid.UUID]
    status: str = "completed"
    created: bool
    replayed: bool
