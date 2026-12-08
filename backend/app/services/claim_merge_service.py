import hashlib
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, aliased

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.evidence import Evidence
from app.models.history import ClaimVersion
from app.models.merge import (
    ClaimEvidenceAttribution,
    ClaimLineageEvent,
    ClaimMergeKey,
    ClaimMergeOperation,
)
from app.schemas.merge import ClaimMergeRequest
from app.services.reconciliation_policy import (
    normalize_predicate,
    normalize_string_value,
)
from app.services.tenant_history import (
    TenantRevisionAssignment,
    allocate_tenant_revision,
)
from app.services.versioning_service import stage_claim_version


class ClaimMergeNotFound(Exception):
    pass


class ClaimMergeConflict(Exception):
    pass


class ClaimMergeIntegrityError(Exception):
    pass


@dataclass(frozen=True)
class ClaimMergeOutcome:
    operation: ClaimMergeOperation
    replayed: bool


def merge_claims(
    db: Session,
    tenant_id: uuid.UUID,
    payload: ClaimMergeRequest,
    idempotency_key: str,
    actor_id: str,
) -> ClaimMergeOutcome:
    """Merge only exact, explicitly scoped and versioned duplicate identities."""
    _require_transaction(db)
    key = _clean_required(idempotency_key, "idempotency key", 255)
    actor = _clean_required(actor_id, "actor", 255)
    reason = _clean_required(payload.reason, "reason", 4_000)
    claim_ids = sorted(payload.claim_ids)
    if len(claim_ids) < 2:
        raise ClaimMergeConflict("At least two distinct claims are required")

    assignment = allocate_tenant_revision(db, tenant_id, "claim_merge")
    request_hash = _request_hash("merge", claim_ids, None, reason, actor)
    prior = _operation_by_key(db, tenant_id, key)
    if prior is not None:
        if prior.request_hash != request_hash:
            raise ClaimMergeConflict("Idempotency key was used for a different merge request")
        return ClaimMergeOutcome(prior, replayed=True)

    claims = _lock_claims(db, tenant_id, claim_ids)
    if len(claims) != len(claim_ids):
        raise ClaimMergeNotFound
    versions = _lock_current_versions(db, tenant_id, claim_ids)
    if len(versions) != len(claim_ids):
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            "One or more claims lack a versioned current baseline.",
        )

    identity_payloads = [_identity_payload(item) for item in versions]
    review_reason = _eligibility_failure(db, tenant_id, claims, versions, identity_payloads)
    identity_hash = _hash(identity_payloads[0]) if all(item is not None for item in identity_payloads) else None
    if review_reason is not None:
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            review_reason, identity_hash,
        )

    identity_payload = identity_payloads[0]
    assert identity_payload is not None
    if any(item != identity_payload for item in identity_payloads[1:]):
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            "Claims do not have the same exact normalized identity.",
        )

    db.execute(
        insert(ClaimMergeKey)
        .values(
            tenant_id=tenant_id,
            identity_hash=identity_hash,
            identity_payload=identity_payload,
        )
        .on_conflict_do_nothing(index_elements=["tenant_id", "identity_hash"])
    )
    merge_key = db.scalar(
        select(ClaimMergeKey)
        .where(
            ClaimMergeKey.tenant_id == tenant_id,
            ClaimMergeKey.identity_hash == identity_hash,
        )
        .with_for_update()
    )
    if merge_key is None:
        raise ClaimMergeIntegrityError("Could not acquire the persisted duplicate identity key")
    if merge_key.identity_payload != identity_payload:
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            "Duplicate identity hash collision; manual investigation is required.",
            identity_hash,
        )

    # Re-read all mutable state after acquiring the dedicated identity lock.
    # An identity has one active canonical root. Later exact duplicates join it.
    established_roots = _active_roots_for_identity(db, tenant_id, identity_hash)
    if len(established_roots) > 1:
        return _record_review(
            db,
            assignment,
            tenant_id,
            key,
            request_hash,
            claim_ids,
            actor,
            reason,
            "Candidates resolve to multiple established canonical groups; review is required.",
            identity_hash,
        )
    root_id = next(iter(established_roots), None)
    working_ids = sorted(set(claim_ids) | ({root_id} if root_id is not None else set()))
    claims = _lock_claims(db, tenant_id, working_ids)
    versions = _lock_current_versions(db, tenant_id, working_ids)
    identity_payloads = [_identity_payload(item) for item in versions]
    review_reason = _eligibility_failure(db, tenant_id, claims, versions, identity_payloads)
    if review_reason is not None or len(versions) != len(working_ids):
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            review_reason or "Claim state changed while the merge was being prepared.",
            identity_hash,
        )
    if any(item != identity_payload for item in identity_payloads):
        return _record_review(
            db, assignment, tenant_id, key, request_hash, claim_ids, actor, reason,
            "Claim identity changed while the merge was being prepared.",
            identity_hash,
        )

    canonical = (
        next(item for item in claims if item.id == root_id)
        if root_id is not None
        else min(claims, key=lambda item: (item.created_at, item.id))
    )
    source_claims = [item for item in claims if item.id != canonical.id]
    operation = ClaimMergeOperation(
        tenant_id=tenant_id,
        operation_kind="merge",
        status="completed",
        idempotency_key=key,
        request_hash=request_hash,
        candidate_claim_ids=[str(item) for item in claim_ids],
        canonical_claim_id=canonical.id,
        parent_operation_id=None,
        identity_hash=identity_hash,
        actor_id=actor,
        reason=reason,
        outcome_reason=None,
        operation_id=assignment.operation_id,
        tenant_revision=assignment.revision,
        created_at=assignment.system_timestamp,
    )
    db.add(operation)
    db.flush()

    evidence_rows = db.scalars(
        select(Evidence)
        .where(Evidence.tenant_id == tenant_id, Evidence.claim_id.in_(claim_ids))
        .order_by(Evidence.claim_id, Evidence.id)
    ).all()
    evidence_by_claim: dict[uuid.UUID, list[Evidence]] = {}
    for evidence in evidence_rows:
        evidence_by_claim.setdefault(evidence.claim_id, []).append(evidence)

    for claim in source_claims:
        prior_status = claim.status
        claim.status = "merged"
        db.add(
            ClaimLineageEvent(
                tenant_id=tenant_id,
                source_claim_id=claim.id,
                canonical_claim_id=canonical.id,
                merge_operation_id=operation.id,
                action="merged_into",
                prior_status=prior_status,
                operation_id=assignment.operation_id,
                tenant_revision=assignment.revision,
                actor_id=actor,
                reason=reason,
                created_at=assignment.system_timestamp,
            )
        )
        for evidence in evidence_by_claim.get(claim.id, []):
            db.add(
                ClaimEvidenceAttribution(
                    tenant_id=tenant_id,
                    source_claim_id=claim.id,
                    canonical_claim_id=canonical.id,
                    evidence_id=evidence.id,
                    merge_operation_id=operation.id,
                    operation_id=assignment.operation_id,
                    system_revision_from=assignment.revision,
                    system_valid_from=assignment.system_timestamp,
                )
            )
        stage_claim_version(db, claim)

    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="claim_merge_completed",
            resource_type="claim",
            resource_id=canonical.id,
            description=reason,
            event_metadata={
                "operation_id": str(operation.id),
                "tenant_revision": assignment.revision,
                "canonical_claim_id": str(canonical.id),
                "source_claim_ids": [str(item.id) for item in source_claims],
                "evidence_ids": [str(item.id) for item in evidence_rows],
                "identity_hash": identity_hash,
            },
        )
    )
    db.flush()
    return ClaimMergeOutcome(operation, replayed=False)


def reverse_claim_merge(
    db: Session,
    tenant_id: uuid.UUID,
    merge_operation_id: uuid.UUID,
    idempotency_key: str,
    reason: str,
    actor_id: str,
) -> ClaimMergeOutcome:
    _require_transaction(db)
    key = _clean_required(idempotency_key, "idempotency key", 255)
    actor = _clean_required(actor_id, "actor", 255)
    reason = _clean_required(reason, "reason", 4_000)
    assignment = allocate_tenant_revision(db, tenant_id, "claim_merge_reversal")
    request_hash = _request_hash("reverse", [], merge_operation_id, reason, actor)
    prior = _operation_by_key(db, tenant_id, key)
    if prior is not None:
        if prior.request_hash != request_hash:
            raise ClaimMergeConflict("Idempotency key was used for a different reversal")
        return ClaimMergeOutcome(prior, replayed=True)

    merge_operation = db.scalar(
        select(ClaimMergeOperation)
        .where(
            ClaimMergeOperation.tenant_id == tenant_id,
            ClaimMergeOperation.id == merge_operation_id,
            ClaimMergeOperation.operation_kind == "merge",
            ClaimMergeOperation.status == "completed",
        )
        .with_for_update()
    )
    if merge_operation is None:
        raise ClaimMergeNotFound
    if merge_operation.identity_hash is not None:
        db.scalar(
            select(ClaimMergeKey)
            .where(
                ClaimMergeKey.tenant_id == tenant_id,
                ClaimMergeKey.identity_hash == merge_operation.identity_hash,
            )
            .with_for_update()
        )
    already_reversed = db.scalar(
        select(ClaimMergeOperation.id).where(
            ClaimMergeOperation.tenant_id == tenant_id,
            ClaimMergeOperation.parent_operation_id == merge_operation.id,
            ClaimMergeOperation.operation_kind == "reverse",
        )
    )
    if already_reversed is not None:
        raise ClaimMergeConflict("This merge has already been reversed")

    candidate_ids = sorted(uuid.UUID(value) for value in merge_operation.candidate_claim_ids)
    canonical_id = merge_operation.canonical_claim_id
    assert canonical_id is not None
    claims = _lock_claims(db, tenant_id, candidate_ids)
    if len(claims) != len(candidate_ids):
        raise ClaimMergeIntegrityError("A merged source claim is missing")
    claims_by_id = {item.id: item for item in claims}
    source_ids = [item for item in candidate_ids if item != canonical_id]
    if any(claims_by_id[item].status != "merged" for item in source_ids):
        raise ClaimMergeConflict("A source claim changed after merge; reversal needs review")

    assignment_versions = _lock_current_versions(db, tenant_id, candidate_ids)
    if len(assignment_versions) != len(candidate_ids):
        raise ClaimMergeIntegrityError("Merge claims lack current version rows")

    lineage_rows = db.scalars(
        select(ClaimLineageEvent)
        .where(
            ClaimLineageEvent.tenant_id == tenant_id,
            ClaimLineageEvent.merge_operation_id == merge_operation.id,
            ClaimLineageEvent.action == "merged_into",
        )
        .order_by(ClaimLineageEvent.source_claim_id)
    ).all()
    prior_status = {item.source_claim_id: item.prior_status for item in lineage_rows}
    if set(prior_status) != set(source_ids) or any(
        status not in {"pending", "accepted"} for status in prior_status.values()
    ):
        raise ClaimMergeIntegrityError("Merge lineage does not provide a restorable prior state")

    reversal = ClaimMergeOperation(
        tenant_id=tenant_id,
        operation_kind="reverse",
        status="completed",
        idempotency_key=key,
        request_hash=request_hash,
        candidate_claim_ids=[str(item) for item in candidate_ids],
        canonical_claim_id=canonical_id,
        parent_operation_id=merge_operation.id,
        identity_hash=merge_operation.identity_hash,
        actor_id=actor,
        reason=reason,
        outcome_reason=None,
        operation_id=assignment.operation_id,
        tenant_revision=assignment.revision,
        created_at=assignment.system_timestamp,
    )
    db.add(reversal)
    db.flush()

    attribution_rows = db.scalars(
        select(ClaimEvidenceAttribution)
        .where(
            ClaimEvidenceAttribution.tenant_id == tenant_id,
            ClaimEvidenceAttribution.merge_operation_id == merge_operation.id,
            ClaimEvidenceAttribution.system_revision_to.is_(None),
        )
        .order_by(ClaimEvidenceAttribution.id)
        .with_for_update()
    ).all()
    for item in attribution_rows:
        item.system_revision_to = assignment.revision
        item.system_valid_to = assignment.system_timestamp

    for source_id in source_ids:
        source = claims_by_id[source_id]
        source.status = prior_status[source_id]
        db.add(
            ClaimLineageEvent(
                tenant_id=tenant_id,
                source_claim_id=source_id,
                canonical_claim_id=canonical_id,
                merge_operation_id=merge_operation.id,
                action="merge_reversed",
                prior_status=prior_status[source_id],
                operation_id=assignment.operation_id,
                tenant_revision=assignment.revision,
                actor_id=actor,
                reason=reason,
                created_at=assignment.system_timestamp,
            )
        )
        stage_claim_version(db, source)

    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="claim_merge_reversed",
            resource_type="claim",
            resource_id=canonical_id,
            description=reason,
            event_metadata={
                "operation_id": str(reversal.id),
                "parent_merge_operation_id": str(merge_operation.id),
                "tenant_revision": assignment.revision,
                "canonical_claim_id": str(canonical_id),
                "restored_claim_ids": [str(item) for item in source_ids],
                "evidence_attribution_ids": [str(item.id) for item in attribution_rows],
            },
        )
    )
    db.flush()
    return ClaimMergeOutcome(reversal, replayed=False)


def _record_review(
    db: Session,
    assignment: TenantRevisionAssignment,
    tenant_id: uuid.UUID,
    key: str,
    request_hash: str,
    claim_ids: list[uuid.UUID],
    actor: str,
    reason: str,
    outcome_reason: str,
    identity_hash: str | None = None,
) -> ClaimMergeOutcome:
    operation = ClaimMergeOperation(
        tenant_id=tenant_id,
        operation_kind="merge",
        status="review_required",
        idempotency_key=key,
        request_hash=request_hash,
        candidate_claim_ids=[str(item) for item in claim_ids],
        canonical_claim_id=None,
        parent_operation_id=None,
        identity_hash=identity_hash,
        actor_id=actor,
        reason=reason,
        outcome_reason=outcome_reason,
        operation_id=assignment.operation_id,
        tenant_revision=assignment.revision,
        created_at=assignment.system_timestamp,
    )
    db.add(operation)
    db.flush()
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="claim_merge_review_required",
            resource_type="claim_merge_operation",
            resource_id=operation.id,
            description=outcome_reason,
            event_metadata={
                "operation_id": str(operation.id),
                "tenant_revision": assignment.revision,
                "candidate_claim_ids": [str(item) for item in claim_ids],
                "identity_hash": identity_hash,
                "reason": reason,
            },
        )
    )
    db.flush()
    return ClaimMergeOutcome(operation, replayed=False)


def _eligibility_failure(db, tenant_id, claims, versions, identity_payloads):
    if len(claims) != len(versions) or any(item is None for item in identity_payloads):
        return "Every claim must have an exact comparable typed value, known scope, and known or unbounded validity endpoints."
    if any(item.status not in {"pending", "accepted"} for item in claims):
        return "Only pending or accepted claims can be merged; existing lifecycle decisions require review."
    claim_ids = [item.id for item in claims]
    conflict = db.scalar(
        select(ConflictCase.id)
        .join(
            conflict_case_claims,
            (conflict_case_claims.c.tenant_id == ConflictCase.tenant_id)
            & (conflict_case_claims.c.conflict_case_id == ConflictCase.id),
        )
        .where(
            ConflictCase.tenant_id == tenant_id,
            conflict_case_claims.c.claim_id.in_(claim_ids),
        )
        .limit(1)
    )
    if conflict is not None:
        return "A candidate belongs to an open or under-review conflict."
    contradiction = db.scalar(
        select(Evidence.id).where(
            Evidence.tenant_id == tenant_id,
            Evidence.claim_id.in_(claim_ids),
            Evidence.evidence_type == "contradicting",
        ).limit(1)
    )
    if contradiction is not None:
        return "Contradicting evidence is attached to a candidate claim."
    reversed_event = aliased(ClaimLineageEvent)
    lineage = db.scalar(
        select(ClaimLineageEvent.id)
        .where(
            ClaimLineageEvent.tenant_id == tenant_id,
            ClaimLineageEvent.source_claim_id.in_(claim_ids),
            ClaimLineageEvent.action == "merged_into",
            ~exists(
                select(reversed_event.id).where(
                    reversed_event.tenant_id == ClaimLineageEvent.tenant_id,
                    reversed_event.source_claim_id == ClaimLineageEvent.source_claim_id,
                    reversed_event.merge_operation_id == ClaimLineageEvent.merge_operation_id,
                    reversed_event.action == "merge_reversed",
                )
            ),
        )
        .limit(1)
    )
    if lineage is not None:
        return "At least one candidate already belongs to a canonical merge; roots are not auto-chained."
    return None


def _active_roots_for_identity(db, tenant_id, identity_hash):
    operation_ids = select(ClaimMergeOperation.id).where(
        ClaimMergeOperation.tenant_id == tenant_id,
        ClaimMergeOperation.operation_kind == "merge",
        ClaimMergeOperation.status == "completed",
        ClaimMergeOperation.identity_hash == identity_hash,
    )
    events = db.scalars(
        select(ClaimLineageEvent)
        .where(
            ClaimLineageEvent.tenant_id == tenant_id,
            ClaimLineageEvent.merge_operation_id.in_(operation_ids),
            ClaimLineageEvent.action == "merged_into",
        )
        .order_by(ClaimLineageEvent.canonical_claim_id, ClaimLineageEvent.source_claim_id)
    ).all()
    if not events:
        return set()
    reversed_events = db.scalars(
        select(ClaimLineageEvent.merge_operation_id, ClaimLineageEvent.source_claim_id)
        .where(
            ClaimLineageEvent.tenant_id == tenant_id,
            ClaimLineageEvent.action == "merge_reversed",
            ClaimLineageEvent.merge_operation_id.in_([item.merge_operation_id for item in events]),
        )
    ).all()
    reversed_pairs = set(reversed_events)
    return {
        item.canonical_claim_id
        for item in events
        if (item.merge_operation_id, item.source_claim_id) not in reversed_pairs
    }


def _identity_payload(version: ClaimVersion) -> dict[str, Any] | None:
    if version.scope is None or version.scope_normalization_version != "scope-v1":
        return None
    if version.valid_from_state not in {"known", "unbounded"}:
        return None
    if version.valid_to_state not in {"known", "unbounded"}:
        return None
    parts = [
        version.object_entity_id is not None,
        version.object_value is not None,
        version.object_data is not None,
    ]
    if sum(parts) != 1:
        return None
    if version.object_entity_id is not None:
        object_identity: dict[str, Any] = {
            "kind": "entity",
            "value": str(version.object_entity_id),
        }
    elif version.object_value is not None:
        object_identity = {
            "kind": "string",
            "value": normalize_string_value(version.object_value),
        }
    else:
        value = version.object_data
        if isinstance(value, bool):
            kind = "boolean"
        elif isinstance(value, int):
            kind = "integer"
        elif isinstance(value, float):
            kind = "float"
        else:
            return None
        object_identity = {"kind": kind, "value": value}
    return {
        "subject_entity_id": str(version.subject_entity_id),
        "predicate": normalize_predicate(version.predicate),
        "object": object_identity,
        "scope_state": "global" if version.scope == {} else "scoped",
        "scope_normalization_version": version.scope_normalization_version,
        "scope": version.scope,
        "valid_from_state": version.valid_from_state,
        "valid_from": _timestamp_value(version.valid_from),
        "valid_to_state": version.valid_to_state,
        "valid_to": _timestamp_value(version.valid_to),
    }


def _timestamp_value(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(UTC).isoformat()


def _lock_claims(db: Session, tenant_id, claim_ids):
    return db.scalars(
        select(Claim)
        .where(Claim.tenant_id == tenant_id, Claim.id.in_(claim_ids))
        .order_by(Claim.id)
        .with_for_update()
    ).all()


def _lock_current_versions(db: Session, tenant_id, claim_ids):
    return db.scalars(
        select(ClaimVersion)
        .where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.claim_id.in_(claim_ids),
            ClaimVersion.system_revision_to.is_(None),
        )
        .order_by(ClaimVersion.claim_id)
    ).all()


def _operation_by_key(db, tenant_id, key):
    return db.scalar(
        select(ClaimMergeOperation)
        .where(
            ClaimMergeOperation.tenant_id == tenant_id,
            ClaimMergeOperation.idempotency_key == key,
        )
        .with_for_update()
    )


def _request_hash(kind, claim_ids, parent_id, reason, actor):
    payload = {
        "kind": kind,
        "claim_ids": [str(item) for item in claim_ids],
        "parent_operation_id": str(parent_id) if parent_id else None,
        "reason": reason,
        "actor_id": actor,
    }
    return _hash(payload)


def _hash(payload):
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()
    return hashlib.sha256(encoded).hexdigest()


def _clean_required(value, label, maximum):
    cleaned = value.strip()
    if not cleaned or len(cleaned) > maximum:
        raise ValueError(f"{label} must contain 1 to {maximum} characters")
    return cleaned


def _require_transaction(db):
    if not db.in_transaction():
        raise RuntimeError("Claim merge operations require an active transaction")

