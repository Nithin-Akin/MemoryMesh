import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.schemas.memory import EvidenceDetails, RetrievedClaimDetails


class ClaimTimelineItem(BaseModel):
    claim: RetrievedClaimDetails
    version_no: int = Field(ge=1)
    system_revision_from: int = Field(ge=1)
    system_revision_to: int | None = Field(default=None, ge=1)
    system_valid_from: datetime
    system_valid_to: datetime | None = None
    change_operation_id: uuid.UUID
    snapshot_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    evidence: list[EvidenceDetails]

    @model_validator(mode="after")
    def validate_system_interval(self) -> "ClaimTimelineItem":
        for value in (self.system_valid_from, self.system_valid_to):
            if value is not None and value.utcoffset() is None:
                raise ValueError("system timestamps must include a UTC offset")
        if (self.system_revision_to is None) != (self.system_valid_to is None):
            raise ValueError("system revision and timestamp end boundaries must match")
        if self.system_revision_to is not None and (
            self.system_valid_to,
            self.system_revision_to,
        ) <= (self.system_valid_from, self.system_revision_from):
            raise ValueError("system interval must end after it starts")
        return self


class ClaimTimelineResponse(BaseModel):
    claim_id: uuid.UUID
    historical_coverage: Literal["versioned_records_only"] = "versioned_records_only"
    items: list[ClaimTimelineItem]
    limit: int
    offset: int
    total: int
