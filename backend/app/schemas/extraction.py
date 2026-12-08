import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    field_validator,
    model_validator,
)

from app.services.scope_policy import normalize_scope

EntityType = Literal["person", "organization", "place", "concept", "other"]
ScalarValue = str | StrictInt | StrictFloat | StrictBool


class ExtractedClaim(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject_name: str = Field(min_length=1, max_length=255)
    subject_type: EntityType
    predicate: str = Field(min_length=1, max_length=150)
    object_value: ScalarValue | None = None
    object_entity_name: str | None = Field(default=None, min_length=1, max_length=255)
    object_entity_type: EntityType | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    scope: dict[str, Any] | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)
    supporting_quote: str = Field(min_length=1, max_length=20_000)

    @field_validator("subject_name", "predicate")
    @classmethod
    def normalize_required_name_and_predicate(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("field must contain non-whitespace text")
        return normalized

    @field_validator("object_entity_name")
    @classmethod
    def optional_entity_name_is_not_blank(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("object_entity_name must not be blank")
        return normalized

    @field_validator("object_value")
    @classmethod
    def normalize_and_bound_scalar(
        cls, value: ScalarValue | None
    ) -> ScalarValue | None:
        if isinstance(value, str):
            normalized = value.strip()
            if not normalized:
                raise ValueError("object_value must not be blank")
            if len(normalized) > 2_000:
                raise ValueError("object_value must be at most 2000 characters")
            return normalized
        return value

    @field_validator("supporting_quote")
    @classmethod
    def quote_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("supporting_quote must not be blank")
        return value

    @field_validator("scope")
    @classmethod
    def scope_is_explicit_and_normalized(
        cls, value: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        return normalize_scope(value)

    @field_validator("valid_from", "valid_to")
    @classmethod
    def temporal_values_are_timezone_aware(
        cls, value: datetime | None
    ) -> datetime | None:
        if value is not None and value.utcoffset() is None:
            raise ValueError("temporal values must include a UTC offset")
        return value

    @model_validator(mode="after")
    def validate_object_and_interval(self) -> "ExtractedClaim":
        has_object_entity = self.object_entity_name is not None
        has_object_value = self.object_value is not None
        if has_object_entity == has_object_value:
            raise ValueError("provide exactly one object value or object entity")
        if has_object_entity != (self.object_entity_type is not None):
            raise ValueError(
                "object_entity_type is required only with object_entity_name"
            )
        if (
            self.valid_from is not None
            and self.valid_to is not None
            and self.valid_to <= self.valid_from
        ):
            raise ValueError("valid_to must be later than valid_from")
        return self


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    claims: list[ExtractedClaim] = Field(max_length=100)


class ExtractionResponse(BaseModel):
    episode_id: uuid.UUID
    status: Literal["completed", "already_completed"]
    claim_count: int
    claim_ids: list[uuid.UUID]
