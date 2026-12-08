import base64
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.schemas.auth import CreateMemberRequest, MembershipUpdateRequest

_EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_SCRYPT_N = 2**14
_SCRYPT_R = 8
_SCRYPT_P = 1
_TOKEN_TYPE = "JWT"


class AuthenticationError(Exception):
    pass


class AuthorizationError(Exception):
    pass


class AuthConfigurationError(Exception):
    pass


class LastActiveOwnerError(Exception):
    pass


class MembershipPermissionError(Exception):
    pass


@dataclass(frozen=True)
class TokenIdentity:
    user_id: uuid.UUID
    tenant_id: uuid.UUID


def normalize_email(email: str) -> str:
    normalized = email.strip().casefold()
    if not _EMAIL_PATTERN.fullmatch(normalized):
        raise ValueError("email address is invalid")
    return normalized


def hash_password(password: str) -> str:
    if len(password) < 12:
        raise ValueError("password must contain at least 12 characters")
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return "$".join(
        (
            "scrypt",
            str(_SCRYPT_N),
            str(_SCRYPT_R),
            str(_SCRYPT_P),
            _b64encode(salt),
            _b64encode(digest),
        )
    )


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, n, r, p, salt_text, expected_text = encoded.split("$", 5)
        if algorithm != "scrypt":
            return False
        expected = _b64decode(expected_text)
        n_value, r_value, p_value = int(n), int(r), int(p)
        salt = _b64decode(salt_text)
        if (
            (n_value, r_value, p_value) != (_SCRYPT_N, _SCRYPT_R, _SCRYPT_P)
            or len(salt) != 16
            or len(expected) != 32
        ):
            return False
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n_value,
            r=r_value,
            p=p_value,
            dklen=len(expected),
        )
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, MemoryError):
        return False


def login(
    db: Session, email: str, password: str, tenant_slug: str
) -> tuple[User, Tenant, TenantMembership, str]:
    try:
        normalized_email = normalize_email(email)
    except ValueError as error:
        verify_password(password, _dummy_password_hash())
        raise AuthenticationError from error
    user = db.scalar(
        select(User).where(
            User.normalized_email == normalized_email,
            User.is_active.is_(True),
        )
    )
    dummy_hash = _dummy_password_hash()
    if user is None:
        verify_password(password, dummy_hash)
        raise AuthenticationError
    if not verify_password(password, user.password_hash):
        raise AuthenticationError

    tenant = db.scalar(
        select(Tenant).where(Tenant.slug == tenant_slug.strip(), Tenant.status == "active")
    )
    if tenant is None:
        raise AuthenticationError
    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.tenant_id == tenant.id,
            TenantMembership.user_id == user.id,
            TenantMembership.is_active.is_(True),
        )
    )
    if membership is None:
        raise AuthenticationError
    return user, tenant, membership, issue_token(user.id, tenant.id)


def issue_token(user_id: uuid.UUID, tenant_id: uuid.UUID) -> str:
    issued_at = int(time.time())
    expires_at = issued_at + settings.access_token_lifetime_minutes * 60
    header = {"alg": "HS256", "typ": _TOKEN_TYPE}
    payload = {
        "sub": str(user_id),
        "tid": str(tenant_id),
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": issued_at,
        "exp": expires_at,
    }
    encoded_header = _b64encode(json.dumps(header, separators=(",", ":")).encode())
    encoded_payload = _b64encode(json.dumps(payload, separators=(",", ":")).encode())
    unsigned = f"{encoded_header}.{encoded_payload}"
    signature = hmac.new(_secret_key(), unsigned.encode(), hashlib.sha256).digest()
    return f"{unsigned}.{_b64encode(signature)}"


def verify_token(token: str) -> TokenIdentity:
    try:
        encoded_header, encoded_payload, encoded_signature = token.split(".", 2)
        unsigned = f"{encoded_header}.{encoded_payload}"
        expected_signature = hmac.new(
            _secret_key(), unsigned.encode(), hashlib.sha256
        ).digest()
        expected_encoded_signature = _b64encode(expected_signature)
        if not hmac.compare_digest(encoded_signature, expected_encoded_signature):
            raise AuthenticationError
        header = json.loads(_b64decode(encoded_header))
        payload = json.loads(_b64decode(encoded_payload))
        if not isinstance(header, dict) or not isinstance(payload, dict):
            raise AuthenticationError
        now = int(time.time())
        if (
            header != {"alg": "HS256", "typ": _TOKEN_TYPE}
            or payload.get("iss") != settings.jwt_issuer
            or payload.get("aud") != settings.jwt_audience
            or not isinstance(payload.get("sub"), str)
            or not isinstance(payload.get("tid"), str)
            or type(payload.get("iat")) is not int
            or type(payload.get("exp")) is not int
            or payload["iat"] > now + 60
            or payload["exp"] <= now
            or payload["exp"] <= payload["iat"]
            or payload["exp"] - payload["iat"]
            > settings.access_token_lifetime_minutes * 60
        ):
            raise AuthenticationError
        return TokenIdentity(uuid.UUID(payload["sub"]), uuid.UUID(payload["tid"]))
    except AuthConfigurationError:
        raise
    except AuthenticationError:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, json.JSONDecodeError) as error:
        raise AuthenticationError from error


def create_member(
    db: Session,
    tenant_id: uuid.UUID,
    payload: CreateMemberRequest,
) -> tuple[User, TenantMembership]:
    _lock_tenant_for_membership_change(db, tenant_id)
    normalized_email = normalize_email(payload.email)
    existing = db.scalar(
        select(User).where(User.normalized_email == normalized_email)
    )
    if existing is not None:
        raise AuthorizationError("Email is already registered; add the existing user as a member")
    user = User(
        email=payload.email.strip(),
        normalized_email=normalized_email,
        password_hash=hash_password(payload.password),
        is_active=True,
    )
    db.add(user)
    db.flush()
    membership = TenantMembership(
        tenant_id=tenant_id,
        user_id=user.id,
        role=payload.role,
        is_active=True,
    )
    db.add(membership)
    db.flush()
    return user, membership


def add_existing_member(
    db: Session, tenant_id: uuid.UUID, email: str, role: str
) -> tuple[User, TenantMembership]:
    _lock_tenant_for_membership_change(db, tenant_id)
    normalized_email = normalize_email(email)
    user = db.scalar(
        select(User).where(
            User.normalized_email == normalized_email,
            User.is_active.is_(True),
        )
    )
    if user is None:
        raise LookupError
    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.user_id == user.id,
        )
    )
    if membership is not None:
        raise AuthorizationError("User is already a member of this tenant")
    membership = TenantMembership(
        tenant_id=tenant_id,
        user_id=user.id,
        role=role,
        is_active=True,
    )
    db.add(membership)
    db.flush()
    return user, membership


def update_membership(
    db: Session,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    payload: MembershipUpdateRequest,
    *,
    actor_role: str,
) -> TenantMembership:
    _lock_tenant_for_membership_change(db, tenant_id)
    membership = db.scalar(
        select(TenantMembership)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.user_id == user_id,
        )
        .with_for_update()
    )
    if membership is None:
        raise LookupError
    if actor_role == "admin" and (
        membership.role in {"owner", "admin"}
        or payload.role in {"owner", "admin"}
    ):
        raise MembershipPermissionError
    if membership.role == "owner" and (
        payload.role != "owner" or not payload.is_active
    ):
        active_owner_count = db.scalar(
            select(func.count(TenantMembership.id))
            .where(
                TenantMembership.tenant_id == tenant_id,
                TenantMembership.role == "owner",
                TenantMembership.is_active.is_(True),
            )
        )
        if active_owner_count <= 1:
            raise LastActiveOwnerError
    membership.role = payload.role
    membership.is_active = payload.is_active
    return membership


def _lock_tenant_for_membership_change(db: Session, tenant_id: uuid.UUID) -> None:
    tenant_id_row = db.scalar(
        select(Tenant.id).where(Tenant.id == tenant_id).with_for_update()
    )
    if tenant_id_row is None:
        raise LookupError


def _secret_key() -> bytes:
    secret = settings.jwt_secret_key.encode("utf-8")
    if len(secret) < 32:
        if settings.app_env.casefold() == "development":
            return b"memorymesh-development-only-secret-key-change-me"
        raise AuthConfigurationError(
            "JWT_SECRET_KEY must contain at least 32 bytes outside development"
        )
    return secret


def _dummy_password_hash() -> str:
    # A stable, non-user secret keeps missing-user and wrong-password checks similar.
    salt = b"memorymesh-auth-dummy"
    digest = hashlib.scrypt(
        b"never-a-valid-user-password",
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=32,
    )
    return "$".join(
        ("scrypt", str(_SCRYPT_N), str(_SCRYPT_R), str(_SCRYPT_P), _b64encode(salt), _b64encode(digest))
    )


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
