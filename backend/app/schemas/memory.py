import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.extraction import EntityType
from app.services.scope_policy import normalize_scope


class MemoryQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=2_000)
    entity_name: str | None = Field(default=None, min_length=1, max_length=255)
    entity_type: EntityType | None = None
    predicate: str | None = Field(default=None, min_length=1, max_length=150)
    as_of_valid_time: datetime | None = None
    known_as_of: datetime | None = None
    known_as_of_revision: int | None = Field(default=None, ge=0, strict=True)
    scope: dict[str, Any] | None = None
    limit: int = Field(default=10, ge=1, le=50, strict=True)

    @field_validator("query", "entity_name", "predicate")
    @classmethod
    def text_filters_must_not_be_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("field must contain non-whitespace text")
        return normalized

    @field_validator("as_of_valid_time", "known_as_of")
    @classmethod
    def valid_time_must_be_timezone_aware(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("timestamps must include a UTC offset")
        return value

    @field_validator("scope")
    @classmethod
    def scope_filter_is_normalized(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return normalize_scope(value)


class RetrievedClaimDetails(BaseModel):
    claim_id: uuid.UUID
    subject_entity_id: uuid.UUID
    subject_text: str | None = Field(default=None, max_length=255)
    subject_entity_name: str = Field(min_length=1, max_length=255)
    predicate: str = Field(min_length=1, max_length=150)
    object_value: str | None = None
    object_data: Any | None = None
    object_entity_id: uuid.UUID | None = None
    object_text: str | None = Field(default=None, max_length=255)
    object_entity_name: str | None = Field(default=None, max_length=255)
    status: Literal[
        "pending", "accepted", "rejected", "superseded", "disputed", "merged", "retracted"
    ]
    confidence: float | None = Field(default=None, ge=0, le=1)
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    valid_from_state: Literal["known", "unknown", "unbounded"] | None = None
    valid_to_state: Literal["known", "unknown", "unbounded"] | None = None
    scope: dict[str, Any] | None = None
    scope_normalization_version: str | None = Field(default=None, max_length=32)
    scope_state: Literal["unknown", "global", "scoped"] = "unknown"

    @field_validator("valid_from", "valid_to")
    @classmethod
    def validity_timestamps_must_be_timezone_aware(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("validity timestamps must include a UTC offset")
        return value

    @model_validator(mode="after")
    def validate_validity_interval(self) -> "RetrievedClaimDetails":
        if self.valid_from_state is None:
            self.valid_from_state = "known" if self.valid_from is not None else "unknown"
        if self.valid_to_state is None:
            self.valid_to_state = "known" if self.valid_to is not None else "unknown"
        if (self.valid_from_state == "known") != (self.valid_from is not None):
            raise ValueError("valid_from must be present exactly when its state is known")
        if (self.valid_to_state == "known") != (self.valid_to is not None):
            raise ValueError("valid_to must be present exactly when its state is known")
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be later than valid_from")
        return self


class EvidenceDetails(BaseModel):
    evidence_id: uuid.UUID
    claim_id: uuid.UUID
    canonical_claim_id: uuid.UUID | None = None
    episode_id: uuid.UUID
    evidence_type: Literal["supporting", "contradicting", "contextual"]
    quote: str | None = Field(default=None, max_length=20_000)
    confidence: float | None = Field(default=None, ge=0, le=1)


class RetrievedEntityMatch(BaseModel):
    entity_id: uuid.UUID
    name: str
    entity_type: EntityType
    resolution: Literal["exact", "verified_alias", "contextually_supported"] = "exact"


class ReconciliationOutcomeSummary(BaseModel):
    audit_event_id: uuid.UUID
    outcome: Literal[
        "unresolved", "incomparable", "conflict", "duplicate", "sequential_change",
        "scope_ambiguous", "coexist"
    ]
    claim_ids: list[uuid.UUID] = Field(max_length=100)
    evidence_ids: list[uuid.UUID] = Field(max_length=200)
    tenant_revision: int | None = Field(default=None, ge=1)
    reason: str | None = Field(default=None, max_length=2_000)
    object_comparison: Literal["equivalent", "different", "incomparable"] | None = None
    temporal_comparison: Literal[
        "not_required", "overlapping", "non_overlapping", "unknown"
    ] | None = None
    conflict_case_id: uuid.UUID | None = None
    created_at: datetime


class MemoryDecisionSummary(BaseModel):
    decision_id: uuid.UUID
    audit_event_id: uuid.UUID | None = None
    decision_type: Literal["accept", "reject", "supersede", "defer", "dismiss"]
    selected_claim_id: uuid.UUID | None
    rationale: str
    decision_method: str
    decided_by: str
    confidence: float | None = Field(default=None, ge=0, le=1)
    evidence_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    superseded_claim_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    case_status_after: Literal["open", "under_review", "resolved", "dismissed"]
    decided_at: datetime
    created_at: datetime


class ConflictDetails(BaseModel):
    conflict_id: uuid.UUID
    conflict_type: str = Field(min_length=1, max_length=100)
    status: Literal["open", "under_review", "resolved", "dismissed"]
    severity: Literal["low", "medium", "high"]
    description: str | None = Field(default=None, max_length=20_000)
    claim_ids: list[uuid.UUID] = Field(max_length=100)
    decisions: list[MemoryDecisionSummary] = Field(default_factory=list, max_length=100)


class MemoryRetrievalCompleteness(BaseModel):
    integrity_errors_detected: bool = False
    historical_coverage_incomplete: bool = False
    candidates_truncated: bool = False
    conflict_expansion_truncated: bool = False
    audit_pair_expansion_truncated: bool = False
    claims_truncated: bool = False
    evidence_truncated: bool = False
    conflicts_truncated: bool = False
    reconciliation_outcomes_truncated: bool = False
    decisions_truncated: bool = False

    @property
    def is_complete(self) -> bool:
        return not any(
            (
                self.candidates_truncated,
                self.integrity_errors_detected,
                self.historical_coverage_incomplete,
                self.conflict_expansion_truncated,
                self.audit_pair_expansion_truncated,
                self.claims_truncated,
                self.evidence_truncated,
                self.conflicts_truncated,
                self.reconciliation_outcomes_truncated,
                self.decisions_truncated,
            )
        )


class MemoryQueryResponse(BaseModel):
    status: Literal["ANSWER", "QUALIFIED_ANSWER", "CLARIFY", "ABSTAIN"]
    answer: str | None = Field(max_length=20_000)
    reason: str = Field(min_length=1, max_length=2_000)
    claims: list[RetrievedClaimDetails] = Field(max_length=500)
    evidence: list[EvidenceDetails] = Field(max_length=5_000)
    conflicts: list[ConflictDetails] = Field(max_length=50)
    entity_matches: list[RetrievedEntityMatch] = Field(default_factory=list, max_length=100)
    reconciliation_outcomes: list[ReconciliationOutcomeSummary] = Field(
        default_factory=list, max_length=100
    )
    retrieval_completeness: MemoryRetrievalCompleteness = Field(
        default_factory=MemoryRetrievalCompleteness
    )
    known_as_of: datetime | None = None
    known_as_of_revision: int | None = Field(default=None, ge=0)
    resolved_system_timestamp: datetime | None = None
    historical_coverage_complete: bool = True
    candidate_count: int = Field(
        default=0,
        ge=0,
        description=(
            "Direct retrieval candidates after entity, predicate, intent, scope, "
            "and context matching, before valid-time filtering and request limit. "
            "Conflict/audit expansion is excluded; completeness flags indicate "
            "whether the bounded candidate scan was truncated."
        ),
    )
    returned_claim_count: int = Field(
        default=0,
        ge=0,
        description=(
            "Claims in this response after valid-time filtering, request limit, "
            "and bounded conflict/audit expansion."
        ),
    )
    temporal_excluded_count: int = Field(default=0, ge=0)
    candidate_channels: list[str] = Field(default_factory=list, max_length=20)


class MemoryListResponse(BaseModel):
    items: list[RetrievedClaimDetails]
    limit: int
    offset: int
    total: int


class MemoryDetails(BaseModel):
    claim: RetrievedClaimDetails
    evidence: list[EvidenceDetails]
    conflict_ids: list[uuid.UUID]
    historical_version_count: int = Field(ge=0)
