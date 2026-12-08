import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.memory import (
    EvidenceDetails,
    MemoryDecisionSummary,
    RetrievedClaimDetails,
)

DecisionType = Literal["accept", "reject", "supersede", "defer", "dismiss"]


class ConflictDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_case_version_no: int = Field(ge=1, strict=True)
    decision_type: DecisionType
    selected_claim_id: uuid.UUID | None = None
    rationale: str = Field(min_length=1, max_length=10_000)
    supporting_evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_selection(self) -> "ConflictDecisionRequest":
        self.rationale = self.rationale.strip()
        if not self.rationale:
            raise ValueError("rationale must contain non-whitespace text")
        needs_claim = self.decision_type in {"accept", "reject", "supersede"}
        if needs_claim and self.selected_claim_id is None:
            raise ValueError(f"{self.decision_type} requires selected_claim_id")
        if not needs_claim and self.selected_claim_id is not None:
            raise ValueError(f"{self.decision_type} requires selected_claim_id to be null")
        if len(set(self.supporting_evidence_ids)) != len(self.supporting_evidence_ids):
            raise ValueError("supporting_evidence_ids must be unique")
        return self


class ConflictDismissRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    expected_case_version_no: int = Field(ge=1, strict=True)
    rationale: str = Field(min_length=1, max_length=10_000)
    supporting_evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def validate_rationale_and_evidence(self) -> "ConflictDismissRequest":
        self.rationale = self.rationale.strip()
        if not self.rationale:
            raise ValueError("rationale must contain non-whitespace text")
        if len(set(self.supporting_evidence_ids)) != len(self.supporting_evidence_ids):
            raise ValueError("supporting_evidence_ids must be unique")
        return self


class MemoryDecisionDetails(MemoryDecisionSummary):
    pass


class ConflictCaseSummary(BaseModel):
    conflict_id: uuid.UUID
    conflict_type: str
    status: Literal["open", "under_review", "resolved", "dismissed"]
    severity: Literal["low", "medium", "high"]
    description: str | None
    created_at: datetime
    updated_at: datetime


class ConflictCaseDetails(ConflictCaseSummary):
    case_version_no: int = Field(ge=1)
    claims: list[RetrievedClaimDetails]
    evidence: list[EvidenceDetails]
    decisions: list[MemoryDecisionDetails]


class ConflictCaseListResponse(BaseModel):
    items: list[ConflictCaseSummary]
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
    total: int = Field(ge=0)


class ConflictDecisionResponse(BaseModel):
    conflict_id: uuid.UUID
    status: Literal["open", "under_review", "resolved", "dismissed"]
    decision: MemoryDecisionDetails
    replayed: bool


class ConflictMaterializationResponse(BaseModel):
    conflict_id: uuid.UUID
    status: Literal["open", "under_review", "resolved", "dismissed"]
    created: bool
