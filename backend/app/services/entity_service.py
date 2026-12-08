import uuid

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session, aliased

from app.models.claim import Claim
from app.models.entity import Entity
from app.models.evidence import Evidence
from app.models.history import ClaimVersion
from app.schemas.entities import (
    EntityDetails,
    EntityListItem,
    EntityPage,
    EntityTimelineItem,
    EntityTimelinePage,
)
from app.schemas.memory import EvidenceDetails, RetrievedClaimDetails


def list_entities(
    db: Session,
    tenant_id: uuid.UUID,
    *,
    entity_type: str | None = None,
    normalized_name: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> EntityPage:
    claim_count = (
        select(func.count(Claim.id))
        .where(
            Claim.tenant_id == tenant_id,
            or_(Claim.subject_entity_id == Entity.id, Claim.object_entity_id == Entity.id),
        )
        .correlate(Entity)
        .scalar_subquery()
    )
    filters = [Entity.tenant_id == tenant_id]
    if entity_type is not None:
        filters.append(Entity.entity_type == entity_type)
    if normalized_name is not None:
        filters.append(Entity.normalized_name == normalized_name)
    total = db.scalar(select(func.count(Entity.id)).where(*filters)) or 0
    rows = db.execute(
        select(Entity, claim_count)
        .where(*filters)
        .order_by(Entity.normalized_name, Entity.entity_type, Entity.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return EntityPage(
        items=[
            EntityListItem(
                entity_id=entity.id,
                name=entity.name,
                entity_type=entity.entity_type,
                claim_count=count,
            )
            for entity, count in rows
        ],
        limit=limit,
        offset=offset,
        total=total,
    )


def get_entity(
    db: Session, tenant_id: uuid.UUID, entity_id: uuid.UUID
) -> EntityDetails | None:
    entity = db.scalar(
        select(Entity).where(Entity.id == entity_id, Entity.tenant_id == tenant_id)
    )
    if entity is None:
        return None
    subject = aliased(Entity)
    object_entity = aliased(Entity)
    rows = db.execute(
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
        .where(
            Claim.tenant_id == tenant_id,
            or_(Claim.subject_entity_id == entity_id, Claim.object_entity_id == entity_id),
        )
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
            scope=claim.scope,
            scope_normalization_version=claim.scope_normalization_version,
            scope_state=(
                "unknown" if claim.scope is None else "global" if not claim.scope else "scoped"
            ),
        )
        for claim, subject_name, object_name in rows
    ]
    claim_ids = [claim.claim_id for claim in claims]
    evidence_rows = []
    if claim_ids:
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
    return EntityDetails(
        entity_id=entity.id,
        name=entity.name,
        entity_type=entity.entity_type,
        claim_count=len(claims),
        claims=claims,
        evidence=evidence,
    )


def get_entity_timeline(
    db: Session,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    *,
    limit: int = 50,
    offset: int = 0,
) -> EntityTimelinePage | None:
    if db.scalar(
        select(Entity.id).where(Entity.id == entity_id, Entity.tenant_id == tenant_id)
    ) is None:
        return None
    filters = [
        ClaimVersion.tenant_id == tenant_id,
        or_(
            ClaimVersion.subject_entity_id == entity_id,
            ClaimVersion.object_entity_id == entity_id,
        ),
    ]
    total = db.scalar(select(func.count(ClaimVersion.id)).where(*filters)) or 0
    versions = db.scalars(
        select(ClaimVersion)
        .where(*filters)
        .order_by(ClaimVersion.system_revision_from.desc(), ClaimVersion.claim_id)
        .limit(limit)
        .offset(offset)
    ).all()
    return EntityTimelinePage(
        entity_id=entity_id,
        items=[
            EntityTimelineItem(
                claim_id=item.claim_id,
                claim_version_id=item.id,
                version_no=item.version_no,
                system_revision_from=item.system_revision_from,
                system_revision_to=item.system_revision_to,
                system_valid_from=item.system_valid_from,
                system_valid_to=item.system_valid_to,
                predicate=item.predicate,
                object_value=item.object_value,
                object_data=item.object_data,
                object_entity_id=item.object_entity_id,
                object_entity_name=item.object_entity_name,
                status=item.status,
                valid_from=item.valid_from,
                valid_to=item.valid_to,
                scope=item.scope,
            )
            for item in versions
        ],
        limit=limit,
        offset=offset,
        total=total,
    )
