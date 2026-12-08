import uuid

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session, aliased

from app.models.claim import Claim
from app.models.conflict import conflict_case_claims
from app.models.entity import Entity
from app.models.evidence import Evidence
from app.models.history import ClaimVersion, ClaimVersionEvidence
from app.schemas.claims import ClaimTimelineItem, ClaimTimelineResponse
from app.schemas.memory import (
    EvidenceDetails,
    MemoryDetails,
    MemoryListResponse,
    RetrievedClaimDetails,
)
from app.services.reconciliation_policy import normalize_predicate


def list_memories(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    subject_entity_id: uuid.UUID | None = None,
    predicate: str | None = None,
    status: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> MemoryListResponse:
    filters = [Claim.tenant_id == tenant_id]
    if subject_entity_id is not None:
        filters.append(Claim.subject_entity_id == subject_entity_id)
    if predicate is not None:
        filters.append(Claim.predicate == normalize_predicate(predicate))
    if status is not None:
        filters.append(Claim.status == status)
    total = db.scalar(select(func.count(Claim.id)).where(*filters)) or 0
    rows = _claim_rows(db, tenant_id, filters, limit=limit, offset=offset)
    return MemoryListResponse(
        items=[_claim_details(claim, subject_name, object_name) for claim, subject_name, object_name in rows],
        limit=limit,
        offset=offset,
        total=total,
    )


def get_memory_details(
    db: Session, tenant_id: uuid.UUID, claim_id: uuid.UUID
) -> MemoryDetails | None:
    rows = _claim_rows(
        db,
        tenant_id,
        [Claim.tenant_id == tenant_id, Claim.id == claim_id],
        limit=1,
        offset=0,
    )
    if not rows:
        return None
    claim, subject_name, object_name = rows[0]
    evidence_rows = db.scalars(
        select(Evidence)
        .where(Evidence.tenant_id == tenant_id, Evidence.claim_id == claim_id)
        .order_by(Evidence.id)
    ).all()
    conflict_ids = db.scalars(
        select(conflict_case_claims.c.conflict_case_id)
        .where(
            conflict_case_claims.c.tenant_id == tenant_id,
            conflict_case_claims.c.claim_id == claim_id,
        )
        .order_by(conflict_case_claims.c.conflict_case_id)
    ).all()
    version_count = db.scalar(
        select(func.count(ClaimVersion.id)).where(
            ClaimVersion.tenant_id == tenant_id,
            ClaimVersion.claim_id == claim_id,
        )
    ) or 0
    return MemoryDetails(
        claim=_claim_details(claim, subject_name, object_name),
        evidence=[
            EvidenceDetails(
                evidence_id=item.id,
                claim_id=item.claim_id,
                episode_id=item.episode_id,
                evidence_type=item.evidence_type,
                quote=item.quote,
                confidence=(float(item.confidence) if item.confidence is not None else None),
            )
            for item in evidence_rows
        ],
        conflict_ids=conflict_ids,
        historical_version_count=version_count,
    )


def _claim_rows(db, tenant_id, filters, *, limit, offset):
    subject = aliased(Entity)
    object_entity = aliased(Entity)
    return db.execute(
        select(Claim, subject.name, object_entity.name)
        .join(
            subject,
            and_(subject.id == Claim.subject_entity_id, subject.tenant_id == tenant_id),
        )
        .outerjoin(
            object_entity,
            and_(
                object_entity.id == Claim.object_entity_id,
                object_entity.tenant_id == tenant_id,
            ),
        )
        .where(*filters)
        .order_by(Claim.created_at.desc(), Claim.id.desc())
        .limit(limit)
        .offset(offset)
    ).all()


def _claim_details(claim, subject_name, object_name):
    return RetrievedClaimDetails(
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
        scope=claim.scope,
        scope_normalization_version=claim.scope_normalization_version,
        scope_state=("unknown" if claim.scope is None else "global" if not claim.scope else "scoped"),
    )


def get_claim_timeline(
    db: Session,
    tenant_id: uuid.UUID,
    claim_id: uuid.UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> ClaimTimelineResponse | None:
    if db.scalar(
        select(Claim.id).where(Claim.id == claim_id, Claim.tenant_id == tenant_id)
    ) is None:
        return None
    filters = [ClaimVersion.tenant_id == tenant_id, ClaimVersion.claim_id == claim_id]
    total = db.scalar(select(func.count(ClaimVersion.id)).where(*filters)) or 0
    versions = db.scalars(
        select(ClaimVersion)
        .where(*filters)
        .order_by(ClaimVersion.system_revision_from, ClaimVersion.version_no)
        .limit(limit)
        .offset(offset)
    ).all()
    version_ids = [version.id for version in versions]
    links = (
        db.execute(
            select(
                ClaimVersionEvidence.claim_version_id,
                ClaimVersionEvidence.claim_id,
                ClaimVersionEvidence.evidence_id,
            )
            .where(
                ClaimVersionEvidence.tenant_id == tenant_id,
                ClaimVersionEvidence.claim_version_id.in_(version_ids),
            )
            .order_by(
                ClaimVersionEvidence.claim_version_id,
                ClaimVersionEvidence.evidence_id,
            )
        ).all()
        if version_ids
        else []
    )
    evidence_ids = {row.evidence_id for row in links}
    evidence_rows = (
        db.scalars(
            select(Evidence)
            .where(Evidence.tenant_id == tenant_id, Evidence.id.in_(evidence_ids))
            .order_by(Evidence.claim_id, Evidence.id)
        ).all()
        if evidence_ids
        else []
    )
    evidence_by_id = {item.id: item for item in evidence_rows}
    evidence_by_version: dict[uuid.UUID, list[EvidenceDetails]] = {}
    for link in links:
        item = evidence_by_id.get(link.evidence_id)
        if item is None or item.claim_id != link.claim_id or link.claim_id != claim_id:
            continue
        evidence_by_version.setdefault(link.claim_version_id, []).append(
            EvidenceDetails(
                evidence_id=item.id,
                claim_id=item.claim_id,
                episode_id=item.episode_id,
                evidence_type=item.evidence_type,
                quote=item.quote,
                confidence=(float(item.confidence) if item.confidence is not None else None),
            )
        )
    return ClaimTimelineResponse(
        claim_id=claim_id,
        items=[
            ClaimTimelineItem(
                claim=RetrievedClaimDetails(
                    claim_id=item.claim_id,
                    subject_entity_id=item.subject_entity_id,
                    subject_entity_name=item.subject_entity_name,
                    predicate=item.predicate,
                    object_value=item.object_value,
                    object_data=item.object_data,
                    object_entity_id=item.object_entity_id,
                    object_entity_name=item.object_entity_name,
                    status=item.status,
                    confidence=(float(item.confidence) if item.confidence is not None else None),
                    valid_from=item.valid_from,
                    valid_to=item.valid_to,
                    valid_from_state=item.valid_from_state,
                    valid_to_state=item.valid_to_state,
                    scope=item.scope,
                    scope_normalization_version=item.scope_normalization_version,
                    scope_state=(
                        "unknown"
                        if item.scope is None
                        else "global"
                        if not item.scope
                        else "scoped"
                    ),
                ),
                version_no=item.version_no,
                system_revision_from=item.system_revision_from,
                system_revision_to=item.system_revision_to,
                system_valid_from=item.system_valid_from,
                system_valid_to=item.system_valid_to,
                change_operation_id=item.change_operation_id,
                snapshot_hash=item.snapshot_hash,
                evidence=evidence_by_version.get(item.id, []),
            )
            for item in versions
        ],
        limit=limit,
        offset=offset,
        total=total,
    )
