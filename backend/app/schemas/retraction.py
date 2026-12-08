import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClaimRetractionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_version_no: int | None = Field(default=None, ge=1, strict=True)
    reason_code: Literal[
        "source_correction",
        "source_withdrawal",
        "extraction_error",
        "duplicate_identity_error",
        "reviewer_withdrawal",
    ]
    rationale: str = Field(min_length=1, max_length=4_000)
    supporting_evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @field_validator("rationale")
    @classmethod
    def rationale_must_not_be_blank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("rationale must contain non-whitespace text")
        return normalized

    @field_validator("supporting_evidence_ids")
    @classmethod
    def evidence_ids_must_be_unique(cls, values: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(values)) != len(values):
            raise ValueError("supporting_evidence_ids must be unique")
        return values


class ClaimRetractionResponse(BaseModel):
    retraction_id: uuid.UUID
    claim_id: uuid.UUID
    status: Literal["retracted"]
    reason_code: str
    tenant_revision: int
    retracted_at: datetime
    replayed: bool
