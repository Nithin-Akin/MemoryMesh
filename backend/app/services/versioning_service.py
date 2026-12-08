import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import event, select
from sqlalchemy.orm import Session

from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.evidence import Evidence
from app.models.history import (
    ClaimVersion,
    ClaimVersionEvidence,
    ConflictCaseVersion,
    ConflictCaseVersionClaim,
    MemoryDecisionVersion,
    MemoryDecisionVersionEvidence,
)
from app.services.history_version_closure import close_history_version
from app.services.tenant_history import (
    TenantRevisionAssignment,
    allocate_tenant_revision,
)

_STAGED_VERSIONS_KEY = "memorymesh_staged_history_versions"


def stage_claim_version(db: Session, claim: Claim) -> None:
    if claim.id is None or claim.tenant_id is None:
        raise ValueError("Claims must be persisted before their versions are staged")
    _stage(db, "claims", claim, "claim_state_changed")


def stage_conflict_case_version(db: Session, conflict: ConflictCase) -> None:
    if conflict.id is None or conflict.tenant_id is None:
        raise ValueError("Conflict cases must be persisted before their versions are staged")
    _stage(db, "conflicts", conflict, "conflict_state_changed")


def stage_memory_decision_version(db: Session, decision: MemoryDecision) -> None:
    if decision.id is None or decision.tenant_id is None:
        raise ValueError("Decisions must be persisted before their versions are staged")
    _stage(db, "decisions", decision, "decision_state_changed")


def _stage(db: Session, collection: str, aggregate: Any, operation_type: str) -> None:
    assignment = allocate_tenant_revision(db, aggregate.tenant_id, operation_type)
    transaction = db.get_transaction()
    context = db.info.get(_STAGED_VERSIONS_KEY)
    if context is None or context["transaction"] is not transaction:
        context = {
            "transaction": transaction,
            "assignment": assignment,
            "claims": {},
            "conflicts": {},
            "decisions": {},
            "finalized": False,
        }
        db.info[_STAGED_VERSIONS_KEY] = context
    elif context["assignment"] != assignment:
        raise RuntimeError("Staged versions do not share one tenant revision")
    if context["finalized"]:
        raise RuntimeError("Cannot stage changes after history versions were finalized")
    context[collection][aggregate.id] = aggregate


@event.listens_for(Session, "before_commit")
def _write_staged_versions_before_commit(db: Session) -> None:
    context = db.info.get(_STAGED_VERSIONS_KEY)
    if context is None or context["transaction"] is not db.get_transaction():
        return
    if db.get_nested_transaction() is not None:
        raise RuntimeError("Versioned state changes cannot commit a nested transaction")
    if context["finalized"]:
        return

    # Flush projections and evidence first, then snapshot their final transaction state.
    db.flush()
    assignment: TenantRevisionAssignment = context["assignment"]
    _write_claim_versions(db, assignment, list(context["claims"].values()))
    _write_conflict_versions(db, assignment, list(context["conflicts"].values()))
    _write_decision_versions(db, assignment, list(context["decisions"].values()))
    context["finalized"] = True
    db.flush()


@event.listens_for(Session, "after_transaction_end")
def _clear_staged_versions_after_transaction(db: Session, transaction) -> None:
    if transaction.parent is not None:
        return
    context = db.info.get(_STAGED_VERSIONS_KEY)
    if context is not None and context["transaction"] is transaction:
        db.info.pop(_STAGED_VERSIONS_KEY, None)


def _write_claim_versions(
    db: Session,
    assignment: TenantRevisionAssignment,
    claims: list[Claim],
) -> None:
    if not claims:
        return
    tenant_id = assignment.tenant_id
    claim_ids = sorted({claim.id for claim in claims})
    # The allocated tenant clock row is held through commit and serializes all
    # application version writes for this tenant. The runtime role deliberately
    # lacks UPDATE on version tables, so locking these rows with FOR UPDATE
    # would fail even when the code only intends to read the current version.
    current_versions = db.scalars(
        select(ClaimVersion)
        .where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.claim_id.in_(claim_ids),
            ClaimVersion.system_revision_to.is_(None),
        )
        .order_by(ClaimVersion.claim_id)
    ).all()
    current_by_claim = {version.claim_id: version for version in current_versions}

    entity_ids = {
        entity_id
        for claim in claims
        for entity_id in (claim.subject_entity_id, claim.object_entity_id)
        if entity_id is not None
    }
    entities = db.scalars(
        select(Entity).where(
            Entity.tenant_id == tenant_id,
            Entity.id.in_(sorted(entity_ids)),
        )
    ).all() if entity_ids else []
    entity_by_id = {entity.id: entity for entity in entities}

    evidence_rows = db.scalars(
        select(Evidence)
        .where(Evidence.tenant_id == tenant_id, Evidence.claim_id.in_(claim_ids))
        .order_by(Evidence.claim_id, Evidence.id)
    ).all()
    evidence_by_claim: dict[uuid.UUID, list[Evidence]] = {}
    for evidence in evidence_rows:
        evidence_by_claim.setdefault(evidence.claim_id, []).append(evidence)

    for claim in sorted(claims, key=lambda item: item.id):
        if claim.tenant_id != tenant_id:
            raise ValueError("A versioned claim must belong to the allocated tenant")
        subject_entity = entity_by_id.get(claim.subject_entity_id)
        if subject_entity is None:
            raise ValueError("Versioned claim subject entity is missing from its tenant")
        object_entity = (
            entity_by_id.get(claim.object_entity_id)
            if claim.object_entity_id is not None
            else None
        )
        if claim.object_entity_id is not None and object_entity is None:
            raise ValueError("Versioned claim object entity is missing from its tenant")

        prior = current_by_claim.get(claim.id)
        if prior is not None and prior.system_revision_from == assignment.revision:
            raise RuntimeError("A claim already has a version in this tenant revision")
        version_no = 1 if prior is None else prior.version_no + 1
        evidence = evidence_by_claim.get(claim.id, [])
        snapshot = {
            "claim_id": str(claim.id),
            "tenant_id": str(tenant_id),
            "version_no": version_no,
            "tenant_revision": assignment.revision,
            "system_valid_from": assignment.system_timestamp,
            "operation_id": str(assignment.operation_id),
            "subject_entity_id": str(claim.subject_entity_id),
            "subject_entity_name": subject_entity.name,
            "subject_entity_type": subject_entity.entity_type,
            "subject_normalized_name": subject_entity.normalized_name,
            "predicate": claim.predicate,
            "object_entity_id": str(claim.object_entity_id) if claim.object_entity_id else None,
            "object_entity_name": object_entity.name if object_entity else None,
            "object_entity_type": object_entity.entity_type if object_entity else None,
            "object_normalized_name": (
                object_entity.normalized_name if object_entity else None
            ),
            "object_value": claim.object_value,
            "object_data": claim.object_data,
            "status": claim.status,
            "confidence": _normalized_confidence(claim.confidence),
            "valid_from_state": "known" if claim.valid_from is not None else "unknown",
            "valid_from": claim.valid_from,
            "valid_to_state": "known" if claim.valid_to is not None else "unknown",
            "valid_to": claim.valid_to,
            "scope": claim.scope,
            "scope_normalization_version": claim.scope_normalization_version,
            "evidence_ids": [str(item.id) for item in evidence],
        }
        if claim.subject_text is not None or claim.object_text is not None:
            snapshot["subject_text"] = claim.subject_text
            snapshot["object_text"] = claim.object_text
        snapshot_hash = _snapshot_hash(snapshot)
        if prior is not None:
            close_history_version(db, assignment, "claim", prior.id)

        version = ClaimVersion(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            claim_id=claim.id,
            version_no=version_no,
            system_revision_from=assignment.revision,
            system_valid_from=assignment.system_timestamp,
            change_operation_id=assignment.operation_id,
            snapshot_hash=snapshot_hash,
            subject_entity_id=claim.subject_entity_id,
            subject_text=claim.subject_text,
            subject_entity_name=subject_entity.name,
            subject_entity_type=subject_entity.entity_type,
            subject_normalized_name=subject_entity.normalized_name,
            predicate=claim.predicate,
            object_entity_id=claim.object_entity_id,
            object_text=claim.object_text,
            object_entity_name=object_entity.name if object_entity else None,
            object_entity_type=object_entity.entity_type if object_entity else None,
            object_normalized_name=(
                object_entity.normalized_name if object_entity else None
            ),
            object_value=claim.object_value,
            object_data=claim.object_data,
            status=claim.status,
            confidence=_confidence_decimal(claim.confidence),
            valid_from_state=snapshot["valid_from_state"],
            valid_from=claim.valid_from,
            valid_to_state=snapshot["valid_to_state"],
            valid_to=claim.valid_to,
            scope=claim.scope,
            scope_normalization_version=claim.scope_normalization_version,
        )
        db.add(version)
        for item in evidence:
            db.add(
                ClaimVersionEvidence(
                    tenant_id=tenant_id,
                    claim_version_id=version.id,
                    claim_id=claim.id,
                    evidence_id=item.id,
                )
            )


def _write_conflict_versions(
    db: Session,
    assignment: TenantRevisionAssignment,
    conflicts: list[ConflictCase],
) -> None:
    if not conflicts:
        return
    tenant_id = assignment.tenant_id
    conflict_ids = sorted({case.id for case in conflicts})
    current_versions = db.scalars(
        select(ConflictCaseVersion)
        .where(
            ConflictCaseVersion.tenant_id == tenant_id,
            ConflictCaseVersion.conflict_case_id.in_(conflict_ids),
            ConflictCaseVersion.system_revision_to.is_(None),
        )
        .order_by(ConflictCaseVersion.conflict_case_id)
    ).all()
    current_by_case = {version.conflict_case_id: version for version in current_versions}
    associations = db.execute(
        select(conflict_case_claims.c.conflict_case_id, conflict_case_claims.c.claim_id)
        .where(
            conflict_case_claims.c.tenant_id == tenant_id,
            conflict_case_claims.c.conflict_case_id.in_(conflict_ids),
        )
        .order_by(conflict_case_claims.c.conflict_case_id, conflict_case_claims.c.claim_id)
    ).all()
    claims_by_case: dict[uuid.UUID, list[uuid.UUID]] = {}
    for case_id, claim_id in associations:
        claims_by_case.setdefault(case_id, []).append(claim_id)

    for case in sorted(conflicts, key=lambda item: item.id):
        if case.tenant_id != tenant_id:
            raise ValueError("A versioned conflict must belong to the allocated tenant")
        prior = current_by_case.get(case.id)
        if prior is not None and prior.system_revision_from == assignment.revision:
            raise RuntimeError("A conflict case already has a version in this tenant revision")
        version = ConflictCaseVersion(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            conflict_case_id=case.id,
            version_no=1 if prior is None else prior.version_no + 1,
            system_revision_from=assignment.revision,
            system_valid_from=assignment.system_timestamp,
            change_operation_id=assignment.operation_id,
            snapshot_hash="0" * 64,
            conflict_type=case.conflict_type,
            description=case.description,
            status=case.status,
            severity=case.severity,
            details=case.details or {},
            associated_claim_ids=[str(value) for value in claims_by_case.get(case.id, [])],
            resolved_at=case.resolved_at,
        )
        payload = {
            "tenant_id": str(tenant_id),
            "conflict_case_id": str(case.id),
            "version_no": version.version_no,
            "tenant_revision": assignment.revision,
            "system_valid_from": assignment.system_timestamp,
            "operation_id": str(assignment.operation_id),
            "conflict_type": version.conflict_type,
            "description": version.description,
            "status": version.status,
            "severity": version.severity,
            "details": version.details,
            "associated_claim_ids": version.associated_claim_ids,
            "resolved_at": version.resolved_at,
        }
        version.snapshot_hash = _snapshot_hash(payload)
        if prior is not None:
            close_history_version(db, assignment, "conflict", prior.id)
        db.add(version)
        for claim_id in claims_by_case.get(case.id, []):
            db.add(
                ConflictCaseVersionClaim(
                    tenant_id=tenant_id,
                    conflict_case_version_id=version.id,
                    conflict_case_id=case.id,
                    claim_id=claim_id,
                )
            )


def _write_decision_versions(
    db: Session,
    assignment: TenantRevisionAssignment,
    decisions: list[MemoryDecision],
) -> None:
    if not decisions:
        return
    tenant_id = assignment.tenant_id
    decision_ids = sorted({decision.id for decision in decisions})
    current_versions = db.scalars(
        select(MemoryDecisionVersion)
        .where(
            MemoryDecisionVersion.tenant_id == tenant_id,
            MemoryDecisionVersion.decision_id.in_(decision_ids),
            MemoryDecisionVersion.system_revision_to.is_(None),
        )
        .order_by(MemoryDecisionVersion.decision_id)
    ).all()
    current_by_decision = {version.decision_id: version for version in current_versions}

    for decision in sorted(decisions, key=lambda item: item.id):
        if decision.tenant_id != tenant_id:
            raise ValueError("A versioned decision must belong to the allocated tenant")
        prior = current_by_decision.get(decision.id)
        if prior is not None and prior.system_revision_from == assignment.revision:
            raise RuntimeError("A decision already has a version in this tenant revision")
        metadata = decision.decision_metadata or {}
        raw_evidence_ids = metadata.get("supporting_evidence_ids", [])
        try:
            evidence_ids = sorted({uuid.UUID(str(value)) for value in raw_evidence_ids})
        except (TypeError, ValueError) as error:
            raise ValueError("Decision contains invalid supporting evidence identifiers") from error
        if evidence_ids:
            existing_evidence_ids = set(
                db.scalars(
                    select(Evidence.id).where(
                        Evidence.tenant_id == tenant_id,
                        Evidence.id.in_(evidence_ids),
                    )
                ).all()
            )
            if existing_evidence_ids != set(evidence_ids):
                raise ValueError("Decision evidence is missing from its tenant")

        version = MemoryDecisionVersion(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            decision_id=decision.id,
            version_no=1 if prior is None else prior.version_no + 1,
            system_revision_from=assignment.revision,
            system_valid_from=assignment.system_timestamp,
            change_operation_id=assignment.operation_id,
            snapshot_hash="0" * 64,
            conflict_case_id=decision.conflict_case_id,
            selected_claim_id=decision.selected_claim_id,
            decision_type=decision.decision_type,
            idempotency_key=decision.idempotency_key,
            rationale=decision.rationale,
            decision_method=decision.decision_method,
            decided_by=decision.decided_by,
            confidence=_confidence_decimal(decision.confidence),
            decision_metadata=metadata,
            decided_at=decision.decided_at,
        )
        payload = {
            "tenant_id": str(tenant_id),
            "decision_id": str(decision.id),
            "version_no": version.version_no,
            "tenant_revision": assignment.revision,
            "system_valid_from": assignment.system_timestamp,
            "operation_id": str(assignment.operation_id),
            "conflict_case_id": str(decision.conflict_case_id),
            "selected_claim_id": str(decision.selected_claim_id) if decision.selected_claim_id else None,
            "decision_type": decision.decision_type,
            "idempotency_key": decision.idempotency_key,
            "rationale": decision.rationale,
            "decision_method": decision.decision_method,
            "decided_by": decision.decided_by,
            "confidence": _normalized_confidence(decision.confidence),
            "decision_metadata": metadata,
            "decided_at": decision.decided_at,
            "supporting_evidence_ids": [str(value) for value in evidence_ids],
        }
        version.snapshot_hash = _snapshot_hash(payload)
        if prior is not None:
            close_history_version(db, assignment, "decision", prior.id)
        db.add(version)
        for evidence_id in evidence_ids:
            db.add(
                MemoryDecisionVersionEvidence(
                    tenant_id=tenant_id,
                    memory_decision_version_id=version.id,
                    evidence_id=evidence_id,
                )
            )


def _snapshot_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_json_default,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _confidence_decimal(value: Any) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(Decimal("0.001"))


def _normalized_confidence(value: Any) -> str | None:
    decimal_value = _confidence_decimal(value)
    return None if decimal_value is None else format(decimal_value, ".3f")


def _json_default(value: Any) -> str:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Snapshot timestamps must be timezone-aware")
        return value.astimezone(UTC).isoformat()
    if isinstance(value, (uuid.UUID, Decimal)):
        return str(value)
    raise TypeError(f"Unsupported version payload type: {type(value).__name__}")
