import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClaimMergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claim_ids: list[uuid.UUID] = Field(min_length=2, max_length=20)
    reason: str = Field(min_length=1, max_length=4_000)

    @field_validator("reason")
    @classmethod
    def reason_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must contain non-whitespace text")
        return value

    @field_validator("claim_ids")
    @classmethod
    def claim_ids_must_be_unique(cls, values: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(values) != len(set(values)):
            raise ValueError("claim_ids must be unique")
        return values


class ClaimMergeReversalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=4_000)

    @field_validator("reason")
    @classmethod
    def reason_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("reason must contain non-whitespace text")
        return value


class ClaimMergeResponse(BaseModel):
    operation_id: uuid.UUID
    operation_kind: Literal["merge", "reverse"]
    status: Literal["completed", "review_required"]
    canonical_claim_id: uuid.UUID | None
    claim_ids: list[uuid.UUID]
    tenant_revision: int = Field(ge=1)
    reason: str
    outcome_reason: str | None
    replayed: bool
