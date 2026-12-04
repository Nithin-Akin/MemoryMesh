from sqlalchemy import select

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.tenant import Tenant


def main() -> None:
    with SessionLocal.begin() as db:
        tenant = db.scalar(
            select(Tenant).where(Tenant.slug == settings.demo_tenant_slug)
        )
        if tenant is None:
            tenant = Tenant(
                name=settings.demo_tenant_name,
                slug=settings.demo_tenant_slug,
                status="active",
            )
            db.add(tenant)
            print(f"Created demo tenant '{settings.demo_tenant_slug}'")
        elif tenant.status != "active":
            raise SystemExit("Configured demo tenant exists but is not active")
        else:
            print(f"Demo tenant '{settings.demo_tenant_slug}' already exists")


if __name__ == "__main__":
    main()
