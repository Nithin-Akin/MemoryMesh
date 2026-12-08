import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    get_current_tenant,
    require_roles,
    require_tenant_history_writes_enabled,
)
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.outbox import OutboxRetryRequest, OutboxRetryResponse
from app.services.outbox_retry_service import (
    OutboxEventNotFound,
    OutboxRetryConflict,
    requeue_failed_extraction,
)

router = APIRouter(prefix="/api/v1/outbox", tags=["outbox operations"])


@router.post(
    "/events/{event_id}/retry",
    response_model=OutboxRetryResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def retry_failed_event(
    event_id: uuid.UUID,
    payload: OutboxRetryRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin")),
) -> OutboxRetryResponse:
    try:
        result = requeue_failed_extraction(
            db,
            tenant.id,
            event_id,
            payload,
            idempotency_key=idempotency_key,
            actor_id=principal.user_id,
        )
        db.commit()
        return result
    except OutboxEventNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="Outbox event not found") from None
    except OutboxRetryConflict as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except Exception:
        db.rollback()
        raise
