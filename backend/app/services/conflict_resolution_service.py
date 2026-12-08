import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.evidence import Evidence
from app.models.history import ConflictCaseVersion
from app.schemas.conflicts import (
    ConflictCaseDetails,
    ConflictCaseListResponse,
    ConflictCaseSummary,
    ConflictDecisionRequest,
    ConflictDecisionResponse,
    ConflictMaterializationResponse,
    MemoryDecisionDetails,
)
from app.schemas.memory import EvidenceDetails, RetrievedClaimDetails
from app.services.reconciliation_policy import normalize_predicate
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
    stage_memory_decision_version,
)

DEMO_REVIEWER_ID = "demo-reviewer (unauthenticated)"
_MATERIALIZABLE_OUTCOMES = {"unresolved", "incomparable"}


class ConflictNotFound(Exception):
    pass


class ConflictAuditNotFound(Exception):
    pass


class InvalidConflictTransition(Exception):
    pass


class StaleConflictVersion(InvalidConflictTransition):
    pass


class ConflictHistoryUnavailable(InvalidConflictTransition):
    pass


class InvalidConflictSelection(Exception):
    pass


class IdempotencyConflict(Exception):
    pass


@dataclass(frozen=True)
class ConflictDecisionOutcome:
    conflict: ConflictCase
    decision: MemoryDecision
    replayed: bool


def list_conflict_cases(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    status: str | None,
    conflict_type: str | None,
    limit: int,
    offset: int,
) -> ConflictCaseListResponse:
    statement = select(ConflictCase).where(ConflictCase.tenant_id == tenant_id)
    if status is not None:
        statement = statement.where(ConflictCase.status == status)
    if conflict_type is not None:
        statement = statement.where(ConflictCase.conflict_type == conflict_type)

    total = db.scalar(select(func.count()).select_from(statement.subquery())) or 0
    cases = db.scalars(
        statement.order_by(ConflictCase.created_at.desc(), ConflictCase.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return ConflictCaseListResponse(
        items=[_case_summary(case) for case in cases],
        limit=limit,
        offset=offset,
        total=total,
    )


def get_conflict_case(
    db: Session, tenant_id: uuid.UUID, conflict_id: uuid.UUID
) -> ConflictCaseDetails | None:
    row = db.execute(
        select(ConflictCase, ConflictCaseVersion.version_no)
        .outerjoin(
            ConflictCaseVersion,
            (ConflictCaseVersion.tenant_id == ConflictCase.tenant_id)
            & (ConflictCaseVersion.conflict_case_id == ConflictCase.id)
            & ConflictCaseVersion.system_revision_to.is_(None),
        )
        .where(
            ConflictCase.id == conflict_id,
            ConflictCase.tenant_id == tenant_id,
        )
    ).one_or_none()
    if row is None:
        return None
    case, case_version_no = row
    return _case_details(db, tenant_id, case, case_version_no)


def materialize_audit_pair(
    db: Session, tenant_id: uuid.UUID, audit_event_id: uuid.UUID
) -> ConflictMaterializationResponse:
    _require_transaction(db)
    assignment = allocate_tenant_revision(db, tenant_id, "conflict_materialized")
    event = db.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.id == audit_event_id,
            AuditEvent.tenant_id == tenant_id,
        )
        .with_for_update()
    )
    if (
        event is None
        or event.action != "claim_pair_reconciled"
        or event.resource_type != "claim_pair"
    ):
        raise ConflictAuditNotFound

    metadata = event.event_metadata or {}
    if metadata.get("outcome") not in _MATERIALIZABLE_OUTCOMES:
        raise InvalidConflictTransition("Only unresolved audit pairs can be materialized")
    try:
        claim_ids = [uuid.UUID(str(value)) for value in metadata["claim_ids"]]
    except (KeyError, TypeError, ValueError) as error:
        raise InvalidConflictTransition("Audit event has invalid claim references") from error
    claim_ids = sorted(set(claim_ids))
    if len(claim_ids) != 2 or event.resource_id != claim_ids[0]:
        raise InvalidConflictTransition("Audit event does not describe one canonical claim pair")

    claims = db.scalars(
        select(Claim)
        .where(Claim.tenant_id == tenant_id, Claim.id.in_(claim_ids))
        .order_by(Claim.id)
        .with_for_update()
    ).all()
    if len(claims) != 2:
        raise InvalidConflictTransition("Both audit claims must exist in this tenant")
    if (
        claims[0].subject_entity_id != claims[1].subject_entity_id
        or normalize_predicate(claims[0].predicate)
        != normalize_predicate(claims[1].predicate)
    ):
        raise InvalidConflictTransition("Audit claims do not share a comparable subject and predicate")

    existing_case = _find_case_for_exact_pair(db, tenant_id, claim_ids)
    if existing_case is not None:
        return ConflictMaterializationResponse(
            conflict_id=existing_case.id,
            status=existing_case.status,
            created=False,
        )

    case = ConflictCase(
        tenant_id=tenant_id,
        conflict_type=f"audit_{metadata['outcome']}",
        description=event.description or "Unresolved reconciliation result requires review.",
        status="open",
        severity="medium",
        details={
            "claim_ids": [str(value) for value in claim_ids],
            "source_audit_event_id": str(event.id),
            "outcome": metadata["outcome"],
            "reason": metadata.get("reason"),
            "object_comparison": metadata.get("object_comparison"),
            "temporal_comparison": metadata.get("temporal_comparison"),
        },
    )
    db.add(case)
    db.flush()
    db.execute(
        conflict_case_claims.insert(),
        [
            {"tenant_id": tenant_id, "conflict_case_id": case.id, "claim_id": claim_id}
            for claim_id in claim_ids
        ],
    )
    db.add(
        AuditEvent(
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=DEMO_REVIEWER_ID,
            action="conflict_materialized_from_audit",
            resource_type="conflict_case",
            resource_id=case.id,
            description="An audit-only unresolved pair was materialized for review.",
            event_metadata={
                "source_audit_event_id": str(event.id),
                "tenant_revision": assignment.revision,
                "claim_ids": [str(value) for value in claim_ids],
                "outcome": metadata["outcome"],
            },
        )
    )
    stage_conflict_case_version(db, case)
    db.flush()
    return ConflictMaterializationResponse(
        conflict_id=case.id,
        status=case.status,
        created=True,
    )


def record_conflict_decision(
    db: Session,
    tenant_id: uuid.UUID,
    conflict_id: uuid.UUID,
    payload: ConflictDecisionRequest,
    idempotency_key: str,
    actor_id: str = DEMO_REVIEWER_ID,
) -> ConflictDecisionOutcome:
    _require_transaction(db)
    key = idempotency_key.strip()
    if not key or len(key) > 255:
        raise InvalidConflictTransition("A nonempty idempotency key of at most 255 characters is required")

    assignment = allocate_tenant_revision(db, tenant_id, "conflict_decision_recorded")

    case = db.scalar(
        select(ConflictCase)
        .where(
            ConflictCase.id == conflict_id,
            ConflictCase.tenant_id == tenant_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if case is None:
        raise ConflictNotFound

    prior = db.scalar(
        select(MemoryDecision).where(
            MemoryDecision.tenant_id == tenant_id,
            MemoryDecision.conflict_case_id == case.id,
            MemoryDecision.idempotency_key == key,
        )
    )
    if prior is not None:
        if not _same_request(prior, payload) or prior.decided_by != actor_id:
            raise IdempotencyConflict
        return ConflictDecisionOutcome(case, prior, replayed=True)

    current_version_no = _current_case_version_no(db, tenant_id, case.id)
    if current_version_no is None:
        raise ConflictHistoryUnavailable(
            "Conflict history version is unavailable; decision was not recorded"
        )
    if payload.expected_case_version_no != current_version_no:
        raise StaleConflictVersion(
            "Conflict case changed since it was loaded; reload and review the latest state"
        )

    if case.status in {"resolved", "dismissed"}:
        raise InvalidConflictTransition("Resolved and dismissed conflicts are terminal")

    associated_claim_ids = list(
        db.scalars(
            select(conflict_case_claims.c.claim_id)
            .where(
                conflict_case_claims.c.tenant_id == tenant_id,
                conflict_case_claims.c.conflict_case_id == case.id,
            )
            .order_by(conflict_case_claims.c.claim_id)
        ).all()
    )
    claims = db.scalars(
        select(Claim)
        .where(
            Claim.tenant_id == tenant_id,
            Claim.id.in_(associated_claim_ids),
        )
        .order_by(Claim.id)
        .with_for_update()
    ).all()
    claims_by_id = {claim.id: claim for claim in claims}
    if len(claims_by_id) != len(associated_claim_ids):
        raise InvalidConflictTransition("Conflict has incomplete tenant-scoped claim associations")

    selected = None
    if payload.selected_claim_id is not None:
        selected = claims_by_id.get(payload.selected_claim_id)
        if selected is None:
            raise InvalidConflictSelection("Selected claim is not associated with this tenant conflict")

    evidence_ids = sorted(set(payload.supporting_evidence_ids))
    if evidence_ids:
        evidence_claims = db.execute(
            select(Evidence.id, Evidence.claim_id, Evidence.evidence_type).where(
                Evidence.tenant_id == tenant_id,
                Evidence.id.in_(evidence_ids),
                Evidence.claim_id.in_(associated_claim_ids),
            )
        ).all()
        if (
            {row.id for row in evidence_claims} != set(evidence_ids)
            or any(row.evidence_type != "supporting" for row in evidence_claims)
        ):
            raise InvalidConflictSelection(
                "Evidence must support a claim in this tenant conflict"
            )

    previous_status = case.status
    claim_status_before = {claim.id: claim.status for claim in claims}
    superseded_claim_ids: list[uuid.UUID] = []
    claims_to_version: dict[uuid.UUID, Claim] = {}
    if payload.decision_type == "accept":
        assert selected is not None
        if selected.status in {"rejected", "superseded"}:
            raise InvalidConflictTransition("A rejected or superseded claim cannot be accepted")
        selected.status = "accepted"
        claims_to_version[selected.id] = selected
        case.status = "resolved"
        case.resolved_at = datetime.now(UTC)
    elif payload.decision_type == "reject":
        assert selected is not None
        if selected.status in {"rejected", "superseded"}:
            raise InvalidConflictTransition("Claim is already rejected or superseded")
        selected.status = "rejected"
        claims_to_version[selected.id] = selected
    elif payload.decision_type == "supersede":
        assert selected is not None
        superseded_claim_ids = _validated_supersession_targets(selected, claims)
        if not superseded_claim_ids:
            raise InvalidConflictTransition(
                "Supersede requires at least one earlier incompatible claim with a fully known, non-overlapping interval"
            )
        for claim_id in superseded_claim_ids:
            claims_by_id[claim_id].status = "superseded"
            claims_to_version[claim_id] = claims_by_id[claim_id]
        selected.status = "accepted"
        claims_to_version[selected.id] = selected
        case.status = "resolved"
        case.resolved_at = datetime.now(UTC)
    elif payload.decision_type == "defer":
        case.status = "under_review"
        case.resolved_at = None
    elif payload.decision_type == "dismiss":
        case.status = "dismissed"
        case.resolved_at = datetime.now(UTC)
    else:  # pragma: no cover - the Pydantic literal excludes this branch.
        raise InvalidConflictTransition("Unsupported decision type")

    decision_metadata = {
        "idempotency_key": key,
        "expected_case_version_no": payload.expected_case_version_no,
        "supporting_evidence_ids": [str(value) for value in evidence_ids],
        "superseded_claim_ids": [str(value) for value in superseded_claim_ids],
        "case_status_before": previous_status,
        "case_status_after": case.status,
    }
    audit_event_id = uuid.uuid4()
    decision_metadata["audit_event_id"] = str(audit_event_id)
    decision = MemoryDecision(
        tenant_id=tenant_id,
        conflict_case_id=case.id,
        selected_claim_id=payload.selected_claim_id,
        decision_type=payload.decision_type,
        idempotency_key=key,
        rationale=payload.rationale,
        decision_method=(
            "manual_demo_review"
            if actor_id == DEMO_REVIEWER_ID
            else "manual_review"
        ),
        decided_by=actor_id,
        confidence=None,
        decision_metadata=decision_metadata,
    )
    db.add(decision)
    db.flush()
    db.add(
        AuditEvent(
            id=audit_event_id,
            tenant_id=tenant_id,
            tenant_revision=assignment.revision,
            actor=actor_id,
            action="conflict_decision_recorded",
            resource_type="conflict_case",
            resource_id=case.id,
            description=payload.rationale,
            event_metadata={
                "decision_id": str(decision.id),
                "tenant_revision": assignment.revision,
                "decision_type": payload.decision_type,
                "selected_claim_id": (
                    str(payload.selected_claim_id)
                    if payload.selected_claim_id is not None
                    else None
                ),
                "supporting_evidence_ids": [str(value) for value in evidence_ids],
                "superseded_claim_ids": [str(value) for value in superseded_claim_ids],
                "case_status_before": previous_status,
                "case_status_after": case.status,
            },
        )
    )
    # Every new reviewer decision advances the case concurrency token,
    # including rejection where the case remains open.
    stage_conflict_case_version(db, case)
    for claim in claims_to_version.values():
        if claim.status != claim_status_before[claim.id]:
            stage_claim_version(db, claim)
    stage_memory_decision_version(db, decision)
    db.flush()
    return ConflictDecisionOutcome(case, decision, replayed=False)


def decision_response(outcome: ConflictDecisionOutcome) -> ConflictDecisionResponse:
    try:
        audit_event_id = uuid.UUID(
            str((outcome.decision.decision_metadata or {})["audit_event_id"])
        )
    except (KeyError, TypeError, ValueError):
        audit_event_id = None
    return ConflictDecisionResponse(
        conflict_id=outcome.conflict.id,
        status=outcome.conflict.status,
        decision=_decision_details(outcome.decision, audit_event_id),
        replayed=outcome.replayed,
    )


def _validated_supersession_targets(selected: Claim, claims: list[Claim]) -> list[uuid.UUID]:
    if (
        selected.status in {"rejected", "superseded"}
        or selected.valid_from is None
        or selected.valid_to is None
    ):
        raise InvalidConflictTransition("Replacement claim must be active with fully known validity")

    targets: list[uuid.UUID] = []
    for candidate in claims:
        if candidate.id == selected.id or candidate.status in {"rejected", "superseded"}:
            continue
        if (
            candidate.subject_entity_id != selected.subject_entity_id
            or normalize_predicate(candidate.predicate) != normalize_predicate(selected.predicate)
        ):
            raise InvalidConflictTransition("Conflict contains claims with inconsistent subject or predicate")
        if _same_value(candidate, selected):
            continue
        if (
            candidate.valid_from is None
            or candidate.valid_to is None
            or candidate.valid_from >= selected.valid_from
            or candidate.valid_to > selected.valid_from
            or selected.valid_to <= candidate.valid_to
        ):
            raise InvalidConflictTransition(
                "All incompatible alternatives must have fully known intervals ending before the replacement starts"
            )
        targets.append(candidate.id)
    return sorted(targets)


def _same_value(left: Claim, right: Claim) -> bool:
    return (
        left.object_entity_id == right.object_entity_id
        and (left.object_entity_id is not None or left.object_data == right.object_data)
        and (
            left.object_entity_id is not None
            or left.object_value is None
            or right.object_value is None
            or " ".join(left.object_value.casefold().split())
            == " ".join(right.object_value.casefold().split())
        )
    )


def _same_request(decision: MemoryDecision, payload: ConflictDecisionRequest) -> bool:
    metadata = decision.decision_metadata or {}
    stored_expected_version = metadata.get("expected_case_version_no")
    return (
        decision.decision_type == payload.decision_type
        and decision.selected_claim_id == payload.selected_claim_id
        and decision.rationale == payload.rationale
        and set(metadata.get("supporting_evidence_ids", []))
        == {str(value) for value in payload.supporting_evidence_ids}
        # Older persisted decisions predate the precondition. Preserve their
        # replay behavior while requiring exact version equality going forward.
        and (
            stored_expected_version is None
            or stored_expected_version == payload.expected_case_version_no
        )
    )


def _current_case_version_no(
    db: Session, tenant_id: uuid.UUID, conflict_id: uuid.UUID
) -> int | None:
    return db.scalar(
        select(ConflictCaseVersion.version_no).where(
            ConflictCaseVersion.tenant_id == tenant_id,
            ConflictCaseVersion.conflict_case_id == conflict_id,
            ConflictCaseVersion.system_revision_to.is_(None),
        )
    )


def _find_case_for_exact_pair(
    db: Session, tenant_id: uuid.UUID, claim_ids: list[uuid.UUID]
) -> ConflictCase | None:
    candidate_case_ids = db.scalars(
        select(conflict_case_claims.c.conflict_case_id)
        .where(
            conflict_case_claims.c.tenant_id == tenant_id,
            conflict_case_claims.c.claim_id.in_(claim_ids),
        )
        .group_by(conflict_case_claims.c.conflict_case_id)
        .having(func.count(func.distinct(conflict_case_claims.c.claim_id)) == len(claim_ids))
        .order_by(conflict_case_claims.c.conflict_case_id)
    ).all()
    for case_id in candidate_case_ids:
        associated = set(
            db.scalars(
                select(conflict_case_claims.c.claim_id).where(
                    conflict_case_claims.c.tenant_id == tenant_id,
                    conflict_case_claims.c.conflict_case_id == case_id,
                )
            ).all()
        )
        if associated == set(claim_ids):
            return db.scalar(
                select(ConflictCase).where(
                    ConflictCase.id == case_id,
                    ConflictCase.tenant_id == tenant_id,
                )
            )
    return None


def _case_summary(case: ConflictCase) -> ConflictCaseSummary:
    return ConflictCaseSummary(
        conflict_id=case.id,
        conflict_type=case.conflict_type,
        status=case.status,
        severity=case.severity,
        description=case.description,
        created_at=case.created_at,
        updated_at=case.updated_at,
    )


def _decision_details(
    decision: MemoryDecision, audit_event_id: uuid.UUID | None = None
) -> MemoryDecisionDetails:
    metadata = decision.decision_metadata or {}
    return MemoryDecisionDetails(
        decision_id=decision.id,
        audit_event_id=audit_event_id,
        decision_type=decision.decision_type,
        selected_claim_id=decision.selected_claim_id,
        rationale=decision.rationale,
        decision_method=decision.decision_method,
        decided_by=decision.decided_by,
        confidence=(float(decision.confidence) if decision.confidence is not None else None),
        evidence_ids=_metadata_uuid_list(metadata, "supporting_evidence_ids"),
        superseded_claim_ids=_metadata_uuid_list(metadata, "superseded_claim_ids"),
        case_status_after=(
            metadata.get("case_status_after")
            if metadata.get("case_status_after")
            in {"open", "under_review", "resolved", "dismissed"}
            else "open"
        ),
        decided_at=decision.decided_at,
        created_at=decision.created_at,
    )


def _case_details(
    db: Session,
    tenant_id: uuid.UUID,
    case: ConflictCase,
    case_version_no: int | None,
) -> ConflictCaseDetails:
    if case_version_no is None:
        raise ConflictHistoryUnavailable(
            "Conflict history version is unavailable; case details cannot be reviewed"
        )
    claim_ids = list(
        db.scalars(
            select(conflict_case_claims.c.claim_id)
            .where(
                conflict_case_claims.c.tenant_id == tenant_id,
                conflict_case_claims.c.conflict_case_id == case.id,
            )
            .order_by(conflict_case_claims.c.claim_id)
        ).all()
    )
    subject = aliased(Entity)
    object_entity = aliased(Entity)
    rows = db.execute(
        select(Claim, subject.name, object_entity.name)
        .join(
            subject,
            (subject.id == Claim.subject_entity_id) & (subject.tenant_id == tenant_id),
        )
        .outerjoin(
            object_entity,
            (object_entity.id == Claim.object_entity_id)
            & (object_entity.tenant_id == tenant_id),
        )
        .where(Claim.tenant_id == tenant_id, Claim.id.in_(claim_ids))
        .order_by(Claim.id)
    ).all()
    claims = [
        RetrievedClaimDetails(
            claim_id=claim.id,
            subject_entity_id=claim.subject_entity_id,
            subject_entity_name=subject_name,
            predicate=claim.predicate,
            object_value=claim.object_value,
            object_data=claim.object_data,
            object_entity_id=claim.object_entity_id,
            object_entity_name=object_name,
            status=claim.status,
            confidence=(float(claim.confidence) if claim.confidence is not None else None),
            valid_from=claim.valid_from,
            valid_to=claim.valid_to,
        )
        for claim, subject_name, object_name in rows
    ]
    evidence_rows = db.scalars(
        select(Evidence)
        .where(Evidence.tenant_id == tenant_id, Evidence.claim_id.in_(claim_ids))
        .order_by(Evidence.claim_id, Evidence.id)
    ).all()
    evidence = [
        EvidenceDetails(
            evidence_id=item.id,
            claim_id=item.claim_id,
            episode_id=item.episode_id,
            evidence_type=item.evidence_type,
            quote=item.quote,
            confidence=(float(item.confidence) if item.confidence is not None else None),
        )
        for item in evidence_rows
    ]
    decisions = db.scalars(
        select(MemoryDecision)
        .where(
            MemoryDecision.tenant_id == tenant_id,
            MemoryDecision.conflict_case_id == case.id,
        )
        .order_by(MemoryDecision.created_at, MemoryDecision.id)
    ).all()
    audit_events = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == "conflict_decision_recorded",
            AuditEvent.resource_type == "conflict_case",
            AuditEvent.resource_id == case.id,
            AuditEvent.event_metadata["decision_id"].astext.in_(
                [str(item.id) for item in decisions]
            ),
        )
        .order_by(AuditEvent.created_at, AuditEvent.id)
    ).all() if decisions else []
    audit_by_decision: dict[uuid.UUID, list[uuid.UUID]] = {}
    for event in audit_events:
        try:
            decision_id = uuid.UUID(str(event.event_metadata["decision_id"]))
        except (KeyError, TypeError, ValueError):
            continue
        audit_by_decision.setdefault(decision_id, []).append(event.id)
    return ConflictCaseDetails(
        **_case_summary(case).model_dump(),
        case_version_no=case_version_no,
        claims=claims,
        evidence=evidence,
        decisions=[
            _decision_details(
                item,
                (audit_by_decision[item.id][0]
                 if len(audit_by_decision.get(item.id, [])) == 1
                 else None),
            )
            for item in decisions
        ],
    )


def _metadata_uuid_list(metadata: dict, key: str) -> list[uuid.UUID]:
    try:
        return [uuid.UUID(str(value)) for value in metadata.get(key, [])][:100]
    except (TypeError, ValueError):
        return []


def _require_transaction(db: Session) -> None:
    if not db.in_transaction():
        raise RuntimeError("Conflict operations must run inside the caller's transaction")
