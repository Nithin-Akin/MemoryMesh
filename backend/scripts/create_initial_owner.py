"""Create the first owner membership for the configured tenant.

Set MEMORYMESH_OWNER_EMAIL and MEMORYMESH_OWNER_PASSWORD in the environment
before running this one-time operator command. Credentials are never printed.
"""

import os

from sqlalchemy import func, select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.tenant import Tenant
from app.models.user import TenantMembership, User
from app.services.auth_service import hash_password, normalize_email


def main() -> None:
    email = os.environ.get("MEMORYMESH_OWNER_EMAIL", "").strip()
    password = os.environ.get("MEMORYMESH_OWNER_PASSWORD", "")
    if not email or not password:
        raise SystemExit(
            "Set MEMORYMESH_OWNER_EMAIL and MEMORYMESH_OWNER_PASSWORD before running."
        )
    normalized_email = normalize_email(email)
    with SessionLocal.begin() as db:
        tenant = db.scalar(
            select(Tenant)
            .where(
                Tenant.slug == settings.demo_tenant_slug,
                Tenant.status == "active",
            )
            .with_for_update()
        )
        if tenant is None:
            raise SystemExit("Configured tenant does not exist; run migrations and seed first.")
        if db.scalar(
            select(func.count(TenantMembership.id)).where(
                TenantMembership.tenant_id == tenant.id,
                TenantMembership.role == "owner",
                TenantMembership.is_active.is_(True),
            )
        ):
            raise SystemExit("An active owner already exists; refusing bootstrap.")
        user = db.scalar(
            select(User).where(User.normalized_email == normalized_email)
        )
        if user is None:
            user = User(
                email=email,
                normalized_email=normalized_email,
                password_hash=hash_password(password),
                is_active=True,
            )
            db.add(user)
            db.flush()
        elif not user.is_active:
            raise SystemExit("Existing account is inactive; reactivate it through an approved operator workflow.")
        membership = db.scalar(
            select(TenantMembership).where(
                TenantMembership.tenant_id == tenant.id,
                TenantMembership.user_id == user.id,
            )
        )
        if membership is None:
            db.add(
                TenantMembership(
                    tenant_id=tenant.id,
                    user_id=user.id,
                    role="owner",
                    is_active=True,
                )
            )
        else:
            membership.role = "owner"
            membership.is_active = True
        user_id = user.id
        tenant_slug = tenant.slug
    print(f"Created initial owner {user_id} for tenant {tenant_slug}.")


if __name__ == "__main__":
    main()
