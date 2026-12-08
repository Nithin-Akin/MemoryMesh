import re
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=1, max_length=1_024)
    tenant_slug: str = Field(min_length=1, max_length=100)

    @field_validator("email", "tenant_slug")
    @classmethod
    def normalize_identifiers(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("field must contain non-whitespace text")
        return normalized

    @field_validator("email")
    @classmethod
    def email_format(cls, value: str) -> str:
        if not _EMAIL_PATTERN.fullmatch(value):
            raise ValueError("email address is invalid")
        return value


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int = Field(gt=0)


class CurrentUserResponse(BaseModel):
    user_id: uuid.UUID
    email: str
    tenant_id: uuid.UUID
    tenant_slug: str
    role: Literal["owner", "admin", "member", "reviewer"]


class CreateMemberRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    password: str = Field(min_length=12, max_length=1_024)
    role: Literal["owner", "admin", "member", "reviewer"] = "member"

    @field_validator("email")
    @classmethod
    def email_is_nonblank(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("email must not be blank")
        if not _EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("email address is invalid")
        return normalized


class AddMembershipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = Field(min_length=3, max_length=320)
    role: Literal["owner", "admin", "member", "reviewer"] = "member"

    @field_validator("email")
    @classmethod
    def email_is_valid(cls, value: str) -> str:
        normalized = value.strip()
        if not _EMAIL_PATTERN.fullmatch(normalized):
            raise ValueError("email address is invalid")
        return normalized


class MembershipUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["owner", "admin", "member", "reviewer"]
    is_active: bool = True


class MembershipResponse(BaseModel):
    user_id: uuid.UUID
    email: str
    tenant_id: uuid.UUID
    role: Literal["owner", "admin", "member", "reviewer"]
    is_active: bool


class MembershipPage(BaseModel):
    items: list[MembershipResponse]
    total: int = Field(ge=0)
    limit: int = Field(ge=1, le=100)
    offset: int = Field(ge=0)
