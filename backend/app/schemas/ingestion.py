import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class IngestionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str = Field(min_length=1, max_length=100_000)
    source_type: str = Field(default="user_statement", min_length=1, max_length=50)
    source_ref: str | None = Field(default=None, max_length=255)
    occurred_at: datetime | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("content must contain non-whitespace text")
        return value

    @field_validator("occurred_at")
    @classmethod
    def occurred_at_must_be_timezone_aware(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("occurred_at must include a UTC offset")
        return value


class IngestionResponse(BaseModel):
    ingestion_id: uuid.UUID
    episode_id: uuid.UUID
    status: str = Field(
        pattern="^(received|queued|processing|completed|failed)$"
    )
    created: bool


class IngestionDetail(IngestionResponse):
    source_type: str
    source_ref: str | None
    content: str
    occurred_at: datetime | None
    recorded_at: datetime
