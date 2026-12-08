import hashlib
import re
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.schemas.tenants import TenantCreateRequest, TenantCreateResponse


class TenantProvisioningConflict(Exception):
    pass


def create_isolated_tenant(
    db: Session,
    actor_id: uuid.UUID,
    payload: TenantCreateRequest,
    *,
    idempotency_key: str,
) -> TenantCreateResponse:
    key = idempotency_key.strip()
    if not key:
        raise ValueError("Idempotency-Key must not be blank")
    user = db.scalar(select(User).where(User.id == actor_id, User.is_active.is_(True)).with_for_update())
    if user is None:
        raise TenantProvisioningConflict("The authenticated owner is unavailable")

    request_hash = hashlib.sha256(payload.name.casefold().encode("utf-8")).hexdigest()
    prior = db.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.action == "tenant_created",
            AuditEvent.resource_type == "tenant",
            AuditEvent.actor == str(actor_id),
            AuditEvent.event_metadata["idempotency_key"].as_string() == key,
        )
        .limit(1)
    )
    if prior is not None:
        if prior.event_metadata.get("request_hash") != request_hash:
            raise TenantProvisioningConflict(
                "Idempotency-Key was already used for a different tenant request"
            )
        existing = db.scalar(select(Tenant).where(Tenant.id == prior.resource_id))
        if existing is None:
            raise TenantProvisioningConflict("The idempotent tenant result is unavailable")
        return _response(existing, actor_id, created=False)

    tenant_id = uuid.uuid4()
    slug = _slug_base(payload.name) + "-" + tenant_id.hex[:12]
    tenant = Tenant(id=tenant_id, name=payload.name, slug=slug)
    db.add(tenant)
    db.flush()
    db.add(
        TenantMembership(
            tenant_id=tenant.id,
            user_id=actor_id,
            role="owner",
            is_active=True,
        )
    )
    db.add(
        AuditEvent(
            tenant_id=tenant.id,
            tenant_revision=None,
            actor=str(actor_id),
            action="tenant_created",
            resource_type="tenant",
            resource_id=tenant.id,
            description="A tenant owner created an isolated tenant.",
            event_metadata={
                "actor_id": str(actor_id),
                "idempotency_key": key,
                "request_hash": request_hash,
            },
        )
    )
    db.flush()
    return _response(tenant, actor_id, created=True)


def _response(tenant: Tenant, actor_id: uuid.UUID, *, created: bool) -> TenantCreateResponse:
    return TenantCreateResponse(
        tenant_id=tenant.id,
        name=tenant.name,
        slug=tenant.slug,
        owner_user_id=actor_id,
        created=created,
    )


def _slug_base(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return (slug or "memorymesh-demo")[:80].strip("-") or "memorymesh-demo"
