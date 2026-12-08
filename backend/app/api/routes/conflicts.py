import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    get_current_tenant,
    require_roles,
    require_tenant_history_writes_enabled,
)
from app.db.session import get_db
from app.models.tenant import Tenant
from app.schemas.conflicts import (
    ConflictCaseDetails,
    ConflictCaseListResponse,
    ConflictDecisionRequest,
    ConflictDecisionResponse,
    ConflictDismissRequest,
    ConflictMaterializationResponse,
)
from app.services.conflict_resolution_service import (
    ConflictAuditNotFound,
    ConflictHistoryUnavailable,
    ConflictNotFound,
    IdempotencyConflict,
    InvalidConflictSelection,
    InvalidConflictTransition,
    StaleConflictVersion,
    decision_response,
    get_conflict_case,
    list_conflict_cases,
    materialize_audit_pair,
    record_conflict_decision,
)

# Conflict reads are tenant-scoped; state-changing reviewer actions require an authorized role.
router = APIRouter(
    prefix="/api/v1/conflicts",
    tags=["conflicts"],
)


@router.get("", response_model=ConflictCaseListResponse)
def list_conflicts(
    status: Literal["open", "under_review", "resolved", "dismissed"] | None = None,
    conflict_type: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> ConflictCaseListResponse:
    return list_conflict_cases(
        db,
        tenant.id,
        status=status,
        conflict_type=conflict_type,
        limit=limit,
        offset=offset,
    )


@router.get("/{conflict_id}", response_model=ConflictCaseDetails)
def read_conflict(
    conflict_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> ConflictCaseDetails:
    try:
        result = get_conflict_case(db, tenant.id, conflict_id)
    except ConflictHistoryUnavailable as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    if result is None:
        raise HTTPException(status_code=404, detail="Conflict not found")
    return result


@router.post(
    "/from-audit/{audit_event_id}", response_model=ConflictMaterializationResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def materialize_conflict(
    audit_event_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
) -> ConflictMaterializationResponse:
    try:
        return _write(
            db, lambda: materialize_audit_pair(db, tenant.id, audit_event_id)
        )
    except ConflictAuditNotFound:
        raise HTTPException(status_code=404, detail="Eligible reconciliation event not found") from None
    except InvalidConflictTransition as error:
        raise HTTPException(status_code=409, detail=str(error)) from None


@router.post(
    "/{conflict_id}/resolve", response_model=ConflictDecisionResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def resolve_conflict(
    conflict_id: uuid.UUID,
    payload: ConflictDecisionRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
) -> ConflictDecisionResponse:
    if payload.decision_type == "dismiss":
        raise HTTPException(status_code=422, detail="Use the dismiss endpoint for dismissal")
    try:
        outcome = _write(
            db,
            lambda: record_conflict_decision(
                db,
                tenant.id,
                conflict_id,
                payload,
                idempotency_key,
                _decision_actor(principal),
            ),
        )
    except ConflictNotFound:
        raise HTTPException(status_code=404, detail="Conflict not found") from None
    except InvalidConflictSelection as error:
        raise HTTPException(status_code=404, detail=str(error)) from None
    except StaleConflictVersion as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ConflictHistoryUnavailable as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except (InvalidConflictTransition, IdempotencyConflict) as error:
        raise HTTPException(status_code=409, detail=str(error) or "Idempotency key conflict") from None
    return decision_response(outcome)


@router.post(
    "/{conflict_id}/dismiss", response_model=ConflictDecisionResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def dismiss_conflict(
    conflict_id: uuid.UUID,
    payload: ConflictDismissRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=255)],
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(require_roles("owner", "admin", "reviewer")),
) -> ConflictDecisionResponse:
    request = ConflictDecisionRequest(
        expected_case_version_no=payload.expected_case_version_no,
        decision_type="dismiss",
        selected_claim_id=None,
        rationale=payload.rationale,
        supporting_evidence_ids=payload.supporting_evidence_ids,
    )
    try:
        outcome = _write(
            db,
            lambda: record_conflict_decision(
                db,
                tenant.id,
                conflict_id,
                request,
                idempotency_key,
                _decision_actor(principal),
            ),
        )
    except ConflictNotFound:
        raise HTTPException(status_code=404, detail="Conflict not found") from None
    except InvalidConflictSelection as error:
        raise HTTPException(status_code=404, detail=str(error)) from None
    except StaleConflictVersion as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except ConflictHistoryUnavailable as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    except (InvalidConflictTransition, IdempotencyConflict) as error:
        raise HTTPException(status_code=409, detail=str(error) or "Idempotency key conflict") from None
    return decision_response(outcome)


def _write(db: Session, operation):
    try:
        if db.in_transaction():
            outcome = operation()
            db.commit()
            return outcome
        with db.begin():
            return operation()
    except IntegrityError as error:
        db.rollback()
        raise InvalidConflictTransition(
            "Conflict state changed or violated a database integrity rule"
        ) from error
    except Exception:
        db.rollback()
        raise


def _decision_actor(principal: CurrentPrincipal) -> str:
    if principal.development_bypass:
        return "demo-reviewer (unauthenticated)"
    return str(principal.user_id)
