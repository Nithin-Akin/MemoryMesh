import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    get_current_tenant,
    require_roles,
    require_tenant_history_reads_enabled,
    require_tenant_history_writes_enabled,
)
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.claims import ClaimTimelineResponse
from app.schemas.merge import (
    ClaimMergeRequest,
    ClaimMergeResponse,
    ClaimMergeReversalRequest,
)
from app.schemas.retraction import ClaimRetractionRequest, ClaimRetractionResponse
from app.services.claim_merge_service import (
    ClaimMergeConflict,
    ClaimMergeIntegrityError,
    ClaimMergeNotFound,
    merge_claims,
    reverse_claim_merge,
)
from app.services.memory_read_service import get_claim_timeline
from app.services.retraction_service import (
    ClaimHistoryUnavailable,
    ClaimRetractionConflict,
    ClaimRetractionNotFound,
    retract_claim,
)

router = APIRouter(tags=["claims"])


@router.post(
    "/api/v1/claims/merge", response_model=ClaimMergeResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def merge_claims_route(
    payload: ClaimMergeRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
) -> ClaimMergeResponse:
    try:
        outcome = merge_claims(
            db, tenant.id, payload, idempotency_key, _actor_id(principal)
        )
        db.commit()
    except ClaimMergeNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="One or more claims not found") from None
    except (ClaimMergeConflict, ClaimMergeIntegrityError) as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except Exception:
        db.rollback()
        raise
    return _merge_response(outcome.operation, outcome.replayed)


@router.post(
    "/api/v1/claims/merge/{operation_id}/reverse",
    response_model=ClaimMergeResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def reverse_claim_merge_route(
    operation_id: uuid.UUID,
    payload: ClaimMergeReversalRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
) -> ClaimMergeResponse:
    try:
        outcome = reverse_claim_merge(
            db,
            tenant.id,
            operation_id,
            idempotency_key,
            payload.reason,
            _actor_id(principal),
        )
        db.commit()
    except ClaimMergeNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="Merge operation not found") from None
    except (ClaimMergeConflict, ClaimMergeIntegrityError) as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except Exception:
        db.rollback()
        raise
    return _merge_response(outcome.operation, outcome.replayed)


def _merge_response(operation, replayed: bool) -> ClaimMergeResponse:
    return ClaimMergeResponse(
        operation_id=operation.id,
        operation_kind=operation.operation_kind,
        status=operation.status,
        canonical_claim_id=operation.canonical_claim_id,
        claim_ids=[uuid.UUID(item) for item in operation.candidate_claim_ids],
        tenant_revision=operation.tenant_revision,
        reason=operation.reason,
        outcome_reason=operation.outcome_reason,
        replayed=replayed,
    )


@router.get(
    "/api/v1/claims/{claim_id}/timeline",
    response_model=ClaimTimelineResponse,
    dependencies=[Depends(require_tenant_history_reads_enabled)],
)
def claim_timeline_route(
    claim_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> ClaimTimelineResponse:
    result = get_claim_timeline(
        db, tenant.id, claim_id, limit=limit, offset=offset
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Claim not found")
    return result


@router.post(
    "/api/v1/memories/{claim_id}/retract", response_model=ClaimRetractionResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
@router.post(
    "/api/v1/claims/{claim_id}/retract", response_model=ClaimRetractionResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def retract_claim_route(
    claim_id: uuid.UUID,
    payload: ClaimRetractionRequest,
    idempotency_key: Annotated[
        str, Header(alias="Idempotency-Key", min_length=1, max_length=255)
    ],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(
        require_roles("owner", "admin", "member", "reviewer")
    ),
) -> ClaimRetractionResponse:
    try:
        outcome = retract_claim(
            db,
            tenant.id,
            claim_id,
            payload,
            idempotency_key,
            _actor_id(principal),
        )
        db.commit()
    except ClaimRetractionNotFound:
        db.rollback()
        raise HTTPException(status_code=404, detail="Claim not found") from None
    except ClaimHistoryUnavailable as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ClaimRetractionConflict as error:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Retraction violated a state or integrity constraint") from None
    except Exception:
        db.rollback()
        raise
    return ClaimRetractionResponse(
        retraction_id=outcome.retraction.id,
        claim_id=outcome.claim.id,
        status="retracted",
        reason_code=outcome.retraction.reason_code,
        tenant_revision=outcome.retraction.tenant_revision,
        retracted_at=outcome.retraction.retracted_at,
        replayed=outcome.replayed,
    )


def _actor_id(principal: CurrentPrincipal) -> str:
    if principal.development_bypass:
        return "development-only-user"
    return str(principal.user_id)
