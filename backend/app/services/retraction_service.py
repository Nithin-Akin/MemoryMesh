import hashlib
import json
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.evidence import Evidence
from app.models.history import ClaimVersion
from app.models.retraction import ClaimRetraction, ClaimRetractionEvidence
from app.schemas.retraction import ClaimRetractionRequest
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import stage_claim_version


class ClaimRetractionNotFound(Exception):
    pass


class ClaimRetractionConflict(Exception):
    pass


class ClaimHistoryUnavailable(Exception):
    pass


@dataclass(frozen=True)
class ClaimRetractionOutcome:
    retraction: ClaimRetraction
    claim: Claim
    replayed: bool


def retract_claim(
    db: Session,
    tenant_id: uuid.UUID,
    claim_id: uuid.UUID,
    payload: ClaimRetractionRequest,
    idempotency_key: str,
    actor_id: str,
) -> ClaimRetractionOutcome:
    """Retract a claim without changing its world-valid interval or evidence."""
    key = idempotency_key.strip()
    actor = actor_id.strip()
    if not key or len(key) > 255:
        raise ValueError("idempotency key must contain 1 to 255 characters")
    if not actor or len(actor) > 255:
        raise ValueError("actor_id must contain 1 to 255 characters")
    if not db.in_transaction():
        raise RuntimeError("Claim retraction must run inside a transaction")

    assignment = allocate_tenant_revision(db, tenant_id, "claim_retraction")
    request_hash = _request_hash(claim_id, payload, actor)
    prior_operation = db.scalar(
        select(ClaimRetraction).where(
            ClaimRetraction.tenant_id == tenant_id,
            ClaimRetraction.idempotency_key == key,
        )
    )
    if prior_operation is not None:
        if prior_operation.request_hash != request_hash:
            raise ClaimRetractionConflict(
                "Idempotency key was already used for a different retraction"
            )
        claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == tenant_id,
                Claim.id == prior_operation.claim_id,
            )
        )
        if claim is None:
            raise RuntimeError("Retraction source claim is missing from its tenant")
        return ClaimRetractionOutcome(prior_operation, claim, replayed=True)

    claim = db.scalar(
        select(Claim)
        .where(Claim.tenant_id == tenant_id, Claim.id == claim_id)
        .with_for_update()
    )
    if claim is None:
        raise ClaimRetractionNotFound

    current_version = db.scalar(
        select(ClaimVersion)
        .where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.claim_id == claim_id,
            ClaimVersion.system_revision_to.is_(None),
        )
    )
    if current_version is None:
        raise ClaimHistoryUnavailable(
            "Claim has no versioned baseline; retraction is unavailable until safe history cutover"
        )
    if (
        payload.expected_version_no is not None
        and current_version.version_no != payload.expected_version_no
    ):
        raise ClaimRetractionConflict("Claim version changed; reload before retrying")
    if claim.status == "retracted":
        raise ClaimRetractionConflict("Claim is already retracted")

    evidence_ids = sorted(payload.supporting_evidence_ids)
    if evidence_ids:
        existing_ids = set(
            db.scalars(
                select(Evidence.id).where(
                    Evidence.tenant_id == tenant_id,
                    Evidence.claim_id == claim_id,
                    Evidence.id.in_(evidence_ids),
                )
            ).all()
        )
        if existing_ids != set(evidence_ids):
            raise ClaimRetractionConflict(
                "Every supporting evidence reference must belong to the claim and tenant"
            )

    claim.status = "retracted"
    retraction = ClaimRetraction(
        tenant_id=tenant_id,
        claim_id=claim_id,
        prior_claim_version_id=current_version.id,
        idempotency_key=key,
        request_hash=request_hash,
        reason_code=payload.reason_code,
        rationale=payload.rationale,
        actor_id=actor,
        operation_id=assignment.operation_id,
        tenant_revision=assignment.revision,
        retracted_at=assignment.system_timestamp,
    )
    db.add(retraction)
    db.flush()
    for evidence_id in evidence_ids:
        db.add(
            ClaimRetractionEvidence(
                tenant_id=tenant_id,
                retraction_id=retraction.id,
                claim_id=claim_id,
                evidence_id=evidence_id,
            )
        )
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="claim_retracted",
            resource_type="claim",
            resource_id=claim_id,
            description=payload.rationale,
            event_metadata={
                "retraction_id": str(retraction.id),
                "reason_code": payload.reason_code,
                "actor_id": actor,
                "tenant_revision": assignment.revision,
                "prior_claim_version_id": str(current_version.id),
                "supporting_evidence_ids": [str(value) for value in evidence_ids],
            },
        )
    )
    stage_claim_version(db, claim)
    db.flush()
    return ClaimRetractionOutcome(retraction, claim, replayed=False)


def _request_hash(
    claim_id: uuid.UUID, payload: ClaimRetractionRequest, actor_id: str
) -> str:
    normalized = {
        "claim_id": str(claim_id),
        "expected_version_no": payload.expected_version_no,
        "reason_code": payload.reason_code,
        "rationale": payload.rationale,
        "supporting_evidence_ids": sorted(
            str(value) for value in payload.supporting_evidence_ids
        ),
        "actor_id": actor_id,
    }
    encoded = json.dumps(normalized, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()
