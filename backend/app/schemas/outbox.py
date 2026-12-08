import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class OutboxRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Literal["provider_recovered", "source_corrected", "operator_reviewed"]


class OutboxRetryResponse(BaseModel):
    event_id: uuid.UUID
    episode_id: uuid.UUID
    status: Literal["pending", "processing", "processed", "failed"]
    attempts: int = Field(ge=0)
    audit_event_id: uuid.UUID
    idempotent_replay: bool
