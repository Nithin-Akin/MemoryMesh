from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import get_db
from app.models.tenant import Tenant


def get_current_tenant(db: Session = Depends(get_db)) -> Tenant:
    """Resolve the controlled demo tenant from server configuration."""
    tenant = db.scalar(
        select(Tenant).where(
            Tenant.slug == settings.demo_tenant_slug,
            Tenant.status == "active",
        )
    )
    if tenant is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Configured demo tenant is unavailable",
        )
    return tenant
