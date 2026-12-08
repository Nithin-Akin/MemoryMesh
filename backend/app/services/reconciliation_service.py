import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.evidence import Evidence
from app.services.reconciliation_policy import (
    ReconciliationDecision,
    ReconciliationOutcome,
    SupportingEvidenceRef,
    normalize_predicate,
    reconcile_pair,
    snapshot_claim,
)
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
)


@dataclass(frozen=True)
class PersistedReconciliation:
    claim_ids: tuple[uuid.UUID, uuid.UUID]
    decision: ReconciliationDecision
    conflict_case_id: uuid.UUID | None


def reconcile_new_claims(
    db: Session, tenant_id: uuid.UUID, new_claims: list[Claim]
) -> list[PersistedReconciliation]:
    """Reconcile new claims against tenant-scoped peers in the caller's transaction."""
    if not new_claims:
        return []
    if not db.in_transaction():
        raise RuntimeError("Reconciliation must run inside the extraction transaction")

    subject_ids = sorted({claim.subject_entity_id for claim in new_claims})
    if any(claim.tenant_id != tenant_id for claim in new_claims):
        raise ValueError("Claim tenant does not match reconciliation tenant")

    assignment = allocate_tenant_revision(db, tenant_id, "claims_reconciled")

    # This stable lock order serializes all reconciliation for each subject and
    # prevents concurrent extraction transactions from missing each other's claims.
    locked_subject_ids = list(
        db.scalars(
            select(Entity.id)
            .where(Entity.tenant_id == tenant_id, Entity.id.in_(subject_ids))
            .order_by(Entity.id)
            .with_for_update()
        ).all()
    )
    if set(locked_subject_ids) != set(subject_ids):
        raise ValueError("A reconciliation subject does not belong to the tenant")

    candidates = list(
        db.scalars(
            select(Claim)
            .where(
                Claim.tenant_id == tenant_id,
                Claim.subject_entity_id.in_(subject_ids),
                Claim.status != "rejected",
            )
            .order_by(Claim.id)
            .with_for_update()
        ).all()
    )
    db.flush()
    supporting_evidence_by_claim: dict[uuid.UUID, list[SupportingEvidenceRef]] = {}
    candidate_claim_ids = {claim.id for claim in candidates} | {
        claim.id for claim in new_claims
    }
    if candidate_claim_ids:
        supporting_rows = db.scalars(
            select(Evidence)
            .where(
                Evidence.tenant_id == tenant_id,
                Evidence.claim_id.in_(candidate_claim_ids),
                Evidence.evidence_type == "supporting",
                Evidence.quote.is_not(None),
            )
            .order_by(Evidence.claim_id, Evidence.episode_id, Evidence.id)
        ).all()
        for item in supporting_rows:
            if item.quote:
                supporting_evidence_by_claim.setdefault(item.claim_id, []).append(
                    SupportingEvidenceRef(item.episode_id, item.quote)
                )
    candidates_by_key: dict[tuple[uuid.UUID, str], list[Claim]] = {}
    candidate_status_before = {candidate.id: candidate.status for candidate in candidates}
    conflicts_to_version: list[ConflictCase] = []
    for candidate in candidates:
        key = (
            candidate.subject_entity_id,
            normalize_predicate(candidate.predicate),
        )
        candidates_by_key.setdefault(key, []).append(candidate)

    results: list[PersistedReconciliation] = []
    seen_pairs: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for new_claim in sorted(new_claims, key=lambda claim: claim.id):
        key = (new_claim.subject_entity_id, normalize_predicate(new_claim.predicate))
        for candidate in candidates_by_key.get(key, []):
            if candidate.id == new_claim.id:
                continue
            pair = tuple(sorted((candidate.id, new_claim.id)))
            if pair in seen_pairs:
                continue
            seen_pairs.add(pair)
            if _pair_was_audited(db, tenant_id, pair):
                continue

            decision = reconcile_pair(
                snapshot_claim(candidate),
                snapshot_claim(new_claim),
                left_supporting_evidence=tuple(
                    supporting_evidence_by_claim.get(candidate.id, ())
                ),
                right_supporting_evidence=tuple(
                    supporting_evidence_by_claim.get(new_claim.id, ())
                ),
            )
            if decision.outcome in {
                ReconciliationOutcome.SKIPPED,
                ReconciliationOutcome.NOT_COMPARABLE,
            }:
                continue

            conflict_case_id = None
            if decision.outcome in {
                ReconciliationOutcome.CONFLICT,
                ReconciliationOutcome.SCOPE_AMBIGUOUS,
                ReconciliationOutcome.UNRESOLVED,
            }:
                conflict_case_id = _create_conflict_case(db, tenant_id, pair, decision)
                conflict = db.scalar(
                    select(ConflictCase).where(
                        ConflictCase.id == conflict_case_id,
                        ConflictCase.tenant_id == tenant_id,
                    )
                )
                if conflict is None:
                    raise RuntimeError("Created conflict case could not be reloaded")
                conflicts_to_version.append(conflict)
                if decision.outcome is ReconciliationOutcome.CONFLICT:
                    for claim in (candidate, new_claim):
                        if claim.status in {"pending", "accepted"}:
                            claim.status = "disputed"

            evidence_ids = list(
                db.scalars(
                    select(Evidence.id)
                    .where(
                        Evidence.tenant_id == tenant_id,
                        Evidence.claim_id.in_(pair),
                    )
                    .order_by(Evidence.id)
                ).all()
            )
            db.add(
                AuditEvent(
                    tenant_id=tenant_id,
                    tenant_revision=assignment.revision,
                    actor="system",
                    action="claim_pair_reconciled",
                    resource_type="claim_pair",
                    resource_id=pair[0],
                    description=decision.reason,
                    event_metadata={
                        "claim_ids": [str(claim_id) for claim_id in pair],
                        "tenant_revision": assignment.revision,
                        "outcome": decision.outcome.value,
                        "reason": decision.reason,
                        "object_comparison": decision.object_relation.value,
                        "temporal_comparison": decision.temporal_relation.value,
                        "validity_interval_semantics": "[valid_from, valid_to)",
                        "evidence_ids": [
                            str(evidence_id) for evidence_id in evidence_ids
                        ],
                        "conflict_case_id": (
                            str(conflict_case_id) if conflict_case_id else None
                        ),
                    },
                )
            )
            results.append(PersistedReconciliation(pair, decision, conflict_case_id))

    claims_to_version = {claim.id: claim for claim in new_claims}
    claims_to_version.update(
        {
            candidate.id: candidate
            for candidate in candidates
            if candidate.status != candidate_status_before[candidate.id]
        }
    )
    for claim in claims_to_version.values():
        stage_claim_version(db, claim)
    for conflict in conflicts_to_version:
        stage_conflict_case_version(db, conflict)
    db.flush()
    return results


def _pair_was_audited(
    db: Session, tenant_id: uuid.UUID, pair: tuple[uuid.UUID, uuid.UUID]
) -> bool:
    events = db.scalars(
        select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "claim_pair_reconciled",
            AuditEvent.resource_type == "claim_pair",
            AuditEvent.resource_id == pair[0],
        )
    ).all()
    expected = [str(claim_id) for claim_id in pair]
    return any(event.event_metadata.get("claim_ids") == expected for event in events)


def _create_conflict_case(
    db: Session,
    tenant_id: uuid.UUID,
    pair: tuple[uuid.UUID, uuid.UUID],
    decision: ReconciliationDecision,
) -> uuid.UUID:
    conflict = ConflictCase(
        tenant_id=tenant_id,
        conflict_type={
            ReconciliationOutcome.CONFLICT: "value_mismatch",
            ReconciliationOutcome.SCOPE_AMBIGUOUS: "scope_ambiguity",
            ReconciliationOutcome.UNRESOLVED: "insufficient_temporal_evidence",
        }.get(decision.outcome, decision.outcome.value),
        description=decision.reason,
        status="open",
        severity="medium",
        details={
            "claim_ids": [str(claim_id) for claim_id in pair],
            "outcome": decision.outcome.value,
            "object_comparison": decision.object_relation.value,
            "temporal_comparison": decision.temporal_relation.value,
            "validity_interval_semantics": "[valid_from, valid_to)",
        },
    )
    db.add(conflict)
    db.flush()
    db.execute(
        conflict_case_claims.insert(),
        [
            {
                "tenant_id": tenant_id,
                "conflict_case_id": conflict.id,
                "claim_id": claim_id,
            }
            for claim_id in pair
        ],
    )
    return conflict.id
