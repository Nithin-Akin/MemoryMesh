import uuid
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.services.auth_service import (
    AuthConfigurationError,
    AuthenticationError,
    verify_token,
)
from app.services.history_cutover_read import lock_tenant_history_cutover_for_read

_DEV_USER_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
_bearer_scheme = HTTPBearer(auto_error=False)
UserRole = Literal["owner", "admin", "member", "reviewer"]


@dataclass(frozen=True)
class CurrentPrincipal:
    user_id: uuid.UUID
    tenant_id: uuid.UUID | None
    email: str
    role: UserRole
    development_bypass: bool = False


def get_current_principal(
    credentials: Annotated[
        HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)
    ] = None,
    db: Session = Depends(get_db),
) -> CurrentPrincipal:
    if credentials is None:
        if settings.app_env.casefold() == "development":
            return CurrentPrincipal(
                user_id=_DEV_USER_ID,
                tenant_id=None,
                email="development-only@invalid.local",
                role="reviewer",
                development_bypass=True,
            )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials.strip()
    if not token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        identity = verify_token(token)
    except AuthConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    except AuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None

    user = db.scalar(
        select(User).where(User.id == identity.user_id, User.is_active.is_(True))
    )
    membership = db.scalar(
        select(TenantMembership).where(
            TenantMembership.user_id == identity.user_id,
            TenantMembership.tenant_id == identity.tenant_id,
            TenantMembership.is_active.is_(True),
        )
    )
    tenant = db.scalar(
        select(Tenant).where(
            Tenant.id == identity.tenant_id,
            Tenant.status == "active",
        )
    )
    if user is None or membership is None or tenant is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Active tenant membership is required",
        )
    return CurrentPrincipal(
        user_id=user.id,
        tenant_id=tenant.id,
        email=user.email,
        role=membership.role,
    )


def get_current_tenant(
    db: Session = Depends(get_db),
    principal: CurrentPrincipal = Depends(get_current_principal),
) -> Tenant:
    if principal.development_bypass:
        tenant = db.scalar(
            select(Tenant).where(
                Tenant.slug == settings.demo_tenant_slug,
                Tenant.status == "active",
            )
        )
    else:
        tenant = db.scalar(
            select(Tenant).where(
                Tenant.id == principal.tenant_id,
                Tenant.status == "active",
            )
        )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configured or authorized tenant is unavailable",
        )
    return tenant


def require_roles(*roles: UserRole):
    allowed = set(roles)

    def dependency(
        principal: CurrentPrincipal = Depends(get_current_principal),
    ) -> CurrentPrincipal:
        if principal.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient tenant role",
            )
        return principal

    return dependency


def require_tenant_history_writes_enabled(
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> None:
    gate_status = lock_tenant_history_cutover_for_read(db, tenant.id)
    if gate_status != "active":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Tenant memory writes are paused for history maintenance",
            headers={"Retry-After": "60"},
        )


def require_tenant_history_reads_enabled(
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> None:
    gate_status = lock_tenant_history_cutover_for_read(db, tenant.id)
    if gate_status != "active":
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Historical reads are paused for tenant history maintenance",
            headers={"Retry-After": "60"},
        )
