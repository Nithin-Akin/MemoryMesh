import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    get_current_principal,
    get_current_tenant,
    require_roles,
)
from app.db.session import get_db
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.schemas.auth import (
    AddMembershipRequest,
    CreateMemberRequest,
    CurrentUserResponse,
    LoginRequest,
    LoginResponse,
    MembershipPage,
    MembershipResponse,
    MembershipUpdateRequest,
)
from app.schemas.tenants import TenantCreateRequest, TenantCreateResponse
from app.services.auth_service import (
    AuthConfigurationError,
    AuthenticationError,
    AuthorizationError,
    LastActiveOwnerError,
    MembershipPermissionError,
    add_existing_member,
    create_member,
    login,
    update_membership,
)
from app.services.tenant_provisioning_service import (
    TenantProvisioningConflict,
    create_isolated_tenant,
)

router = APIRouter(prefix="/api/v1", tags=["authentication"])


@router.post("/auth/login", response_model=LoginResponse)
def login_route(payload: LoginRequest, db: Session = Depends(get_db)) -> LoginResponse:
    try:
        _user, _tenant, _membership, token = login(
            db, payload.email, payload.password, payload.tenant_slug
        )
    except AuthConfigurationError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured",
        ) from None
    except AuthenticationError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Email, password, or tenant is invalid",
            headers={"WWW-Authenticate": "Bearer"},
        ) from None
    return LoginResponse(
        access_token=token,
        expires_in=settings_token_lifetime_seconds(),
    )


@router.get("/auth/me", response_model=CurrentUserResponse)
def current_user(
    principal: CurrentPrincipal = Depends(get_current_principal),
    tenant: Tenant = Depends(get_current_tenant),
) -> CurrentUserResponse:
    if principal.development_bypass:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Development bypass has no persisted user account",
        )
    return CurrentUserResponse(
        user_id=principal.user_id,
        email=principal.email,
        tenant_id=tenant.id,
        tenant_slug=tenant.slug,
        role=principal.role,
    )


@router.post("/tenants", response_model=TenantCreateResponse, status_code=201)
def create_tenant(
    payload: TenantCreateRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    db: Session = Depends(get_db),
    _tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner")),
) -> TenantCreateResponse:
    try:
        response = create_isolated_tenant(
            db,
            principal.user_id,
            payload,
            idempotency_key=idempotency_key,
        )
        db.commit()
        return response
    except TenantProvisioningConflict as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Tenant creation conflicted with current state") from None
    except Exception:
        db.rollback()
        raise


@router.get("/tenants/members", response_model=MembershipPage)
def list_tenant_members(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    _principal: CurrentPrincipal = Depends(require_roles("owner", "admin")),
) -> MembershipPage:
    total = db.scalar(
        select(func.count(TenantMembership.id)).where(
            TenantMembership.tenant_id == tenant.id
        )
    )
    rows = db.execute(
        select(TenantMembership, User)
        .join(User, User.id == TenantMembership.user_id)
        .where(TenantMembership.tenant_id == tenant.id)
        .order_by(User.normalized_email, User.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return MembershipPage(
        items=[
            MembershipResponse(
                user_id=user.id,
                email=user.email,
                tenant_id=tenant.id,
                role=membership.role,
                is_active=membership.is_active and user.is_active,
            )
            for membership, user in rows
        ],
        total=total or 0,
        limit=limit,
        offset=offset,
    )


@router.post("/tenants/members", response_model=MembershipResponse, status_code=201)
def create_tenant_member(
    payload: CreateMemberRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin")),
) -> MembershipResponse:
    if principal.role == "admin" and payload.role in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Admins cannot grant owner or admin roles")
    try:
        user, membership = create_member(db, tenant.id, payload)
        db.commit()
    except AuthorizationError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Membership or account already exists") from None
    except Exception:
        db.rollback()
        raise
    return MembershipResponse(
        user_id=user.id,
        email=user.email,
        tenant_id=tenant.id,
        role=membership.role,
        is_active=membership.is_active,
    )


@router.post("/tenants/memberships", response_model=MembershipResponse, status_code=201)
def add_existing_tenant_member(
    payload: AddMembershipRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin")),
) -> MembershipResponse:
    if principal.role == "admin" and payload.role in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="Admins cannot grant owner or admin roles")
    try:
        user, membership = add_existing_member(
            db, tenant.id, payload.email, payload.role
        )
        db.commit()
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Active user account not found") from None
    except AuthorizationError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Membership already exists") from None
    except Exception:
        db.rollback()
        raise
    return MembershipResponse(
        user_id=user.id,
        email=user.email,
        tenant_id=tenant.id,
        role=membership.role,
        is_active=membership.is_active,
    )


@router.patch("/tenants/members/{user_id}", response_model=MembershipResponse)
def update_tenant_member(
    user_id: uuid.UUID,
    payload: MembershipUpdateRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin")),
) -> MembershipResponse:
    try:
        membership = update_membership(
            db,
            tenant.id,
            user_id,
            payload,
            actor_role=principal.role,
        )
        user = db.scalar(select(User).where(User.id == user_id))
        if user is None:
            raise HTTPException(status_code=404, detail="User not found")
        db.commit()
    except LookupError:
        db.rollback()
        raise HTTPException(status_code=404, detail="Tenant membership not found") from None
    except MembershipPermissionError:
        db.rollback()
        raise HTTPException(status_code=403, detail="Admins cannot change owner/admin membership") from None
    except LastActiveOwnerError:
        db.rollback()
        raise HTTPException(status_code=409, detail="The last active owner cannot be removed") from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Membership update conflicts with current state") from None
    except Exception:
        db.rollback()
        raise
    return MembershipResponse(
        user_id=user.id,
        email=user.email,
        tenant_id=tenant.id,
        role=membership.role,
        is_active=membership.is_active,
    )


def settings_token_lifetime_seconds() -> int:
    from app.core.config import settings

    return settings.access_token_lifetime_minutes * 60
