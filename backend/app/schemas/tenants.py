import uuid

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TenantCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=3, max_length=150)

    @field_validator("name")
    @classmethod
    def tenant_name_is_not_blank(cls, value: str) -> str:
        normalized = " ".join(value.split())
        if len(normalized) < 3:
            raise ValueError("tenant name must contain at least three characters")
        return normalized


class TenantCreateResponse(BaseModel):
    tenant_id: uuid.UUID
    name: str
    slug: str
    owner_user_id: uuid.UUID
    created: bool
