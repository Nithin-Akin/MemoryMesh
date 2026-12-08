"""Exact, tenant-scoped entity and explicitly verified alias resolution."""

import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.entity import Entity, EntityAlias, EntityAliasVersion
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.services.extraction_service import normalize_entity_name
from app.services.history_version_closure import close_history_version
from app.services.tenant_history import allocate_tenant_revision


@dataclass(frozen=True)
class EntityResolution:
    kind: str
    entities: tuple[Entity, ...]
    alias_ids: tuple[uuid.UUID, ...] = ()
    linked_entities: tuple[Entity, ...] = ()


def resolve_entity_reference(
    db: Session, tenant_id: uuid.UUID, name: str, entity_type: str | None = None
) -> EntityResolution:
    normalized = normalize_entity_name(name)
    exact = db.scalars(
        select(Entity).where(
            Entity.tenant_id == tenant_id,
            Entity.normalized_name == normalized,
            *([Entity.entity_type == entity_type] if entity_type else []),
        ).order_by(Entity.id)
    ).all()
    aliases = db.scalars(
        select(EntityAlias).where(
            EntityAlias.tenant_id == tenant_id,
            EntityAlias.normalized_alias == normalized,
            EntityAlias.status == "verified",
            *([EntityAlias.entity_type == entity_type] if entity_type else []),
        ).order_by(EntityAlias.id)
    ).all()
    choices: dict[uuid.UUID, Entity] = {item.id: item for item in exact}
    explicitly_linked: dict[uuid.UUID, Entity] = {}
    for alias in aliases:
        target = db.scalar(select(Entity).where(
            Entity.tenant_id == tenant_id, Entity.id == alias.entity_id,
            Entity.entity_type == alias.entity_type,
        ))
        if target is None:
            continue
        if exact and alias.source_entity_id not in {item.id for item in exact}:
            choices.update({item.id: item for item in exact})
            choices[target.id] = target
        else:
            choices[target.id] = target
            if alias.source_entity_id in {item.id for item in exact}:
                explicitly_linked[alias.source_entity_id] = next(
                    item for item in exact if item.id == alias.source_entity_id
                )
    if explicitly_linked and len(choices) == 1:
        target = next(iter(choices.values()))
        return EntityResolution(
            "verified_alias", (target,), tuple(a.id for a in aliases),
            tuple(explicitly_linked[key] for key in sorted(explicitly_linked)),
        )
    values = tuple(choices[key] for key in sorted(choices))
    if len(values) > 1:
        return EntityResolution("ambiguous", values, tuple(a.id for a in aliases))
    if aliases and values:
        return EntityResolution("verified_alias", values, (aliases[0].id,))
    if exact:
        return EntityResolution("exact", values)
    return EntityResolution("unresolved", ())


def record_entity_alias(
    db: Session,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    alias: str,
    entity_type: str,
    actor: str,
    *,
    source_entity_id: uuid.UUID | None = None,
    rationale: str | None = None,
) -> EntityAlias:
    alias = " ".join(alias.split())
    if not alias or len(alias) > 255:
        raise ValueError("Alias must contain 1 to 255 non-whitespace characters")
    entities = db.scalars(select(Entity).where(
        Entity.tenant_id == tenant_id,
        Entity.id.in_([item for item in (entity_id, source_entity_id) if item is not None]),
    )).all()
    if entity_id not in {item.id for item in entities} or (
        source_entity_id is not None and source_entity_id not in {item.id for item in entities}
    ):
        raise ValueError("Alias entities must belong to the tenant")
    entity_by_id = {item.id: item for item in entities}
    if entity_by_id[entity_id].entity_type != entity_type or (
        source_entity_id is not None
        and entity_by_id[source_entity_id].entity_type != entity_type
    ):
        raise ValueError("Alias entity types must match the canonical entity type")
    allocate_tenant_revision(db, tenant_id, "entity_alias_recorded")
    row = EntityAlias(
        tenant_id=tenant_id, entity_id=entity_id, source_entity_id=source_entity_id,
        entity_type=entity_type, alias=alias,
        normalized_alias=normalize_entity_name(alias), status="unverified",
        verified_by=None, rationale=rationale,
    )
    db.add(row)
    db.flush()
    _version_alias(db, row, "entity_alias_recorded")
    db.add(AuditEvent(
        tenant_id=tenant_id, tenant_revision=db.info["memorymesh_tenant_history_assignment"][1].revision,
        actor=actor, action="entity_alias_recorded", resource_type="entity_alias", resource_id=row.id,
        description="An unverified exact entity alias was recorded",
        event_metadata={"entity_id": str(entity_id), "source_entity_id": str(source_entity_id) if source_entity_id else None},
    ))
    return row


def verify_entity_alias(
    db: Session,
    tenant_id: uuid.UUID,
    alias_id: uuid.UUID,
    evidence_id: uuid.UUID,
    actor: str,
    rationale: str,
) -> EntityAlias:
    row = db.scalar(select(EntityAlias).where(
        EntityAlias.tenant_id == tenant_id, EntityAlias.id == alias_id
    ).with_for_update())
    if row is None:
        raise ValueError("Alias not found in tenant")
    evidence = db.scalar(select(Evidence).where(
        Evidence.tenant_id == tenant_id, Evidence.id == evidence_id,
    ))
    if evidence is None:
        raise ValueError("Verification evidence not found in tenant")
    episode = db.scalar(select(Episode).where(
        Episode.tenant_id == tenant_id, Episode.id == evidence.episode_id,
    ))
    quote = evidence.quote or ""
    if episode is None or not quote or quote not in episode.content:
        raise ValueError("Alias evidence must be an exact quote from a tenant episode")
    canonical = db.scalar(select(Entity).where(
        Entity.tenant_id == tenant_id, Entity.id == row.entity_id
    ))
    if canonical is None or not _explicit_alias_relation(quote, row.alias, canonical.name):
        raise ValueError("Evidence does not explicitly state the alias relationship")
    assignment = allocate_tenant_revision(db, tenant_id, "entity_alias_verified")
    row.status = "verified"
    row.verification_evidence_id = evidence.id
    row.verified_by = actor
    row.rationale = rationale
    db.flush()
    _version_alias(db, row, "entity_alias_verified")
    db.add(AuditEvent(
        tenant_id=tenant_id, tenant_revision=assignment.revision, actor=actor,
        action="entity_alias_verified", resource_type="entity_alias", resource_id=row.id,
        description=rationale,
        event_metadata={"entity_id": str(row.entity_id), "evidence_id": str(evidence.id)},
    ))
    return row


def revoke_entity_alias(
    db: Session, tenant_id: uuid.UUID, alias_id: uuid.UUID, actor: str, rationale: str
) -> EntityAlias:
    row = db.scalar(select(EntityAlias).where(
        EntityAlias.tenant_id == tenant_id, EntityAlias.id == alias_id
    ).with_for_update())
    if row is None:
        raise ValueError("Alias not found in tenant")
    assignment = allocate_tenant_revision(db, tenant_id, "entity_alias_revoked")
    row.status = "revoked"
    row.verified_by = actor
    row.rationale = rationale
    db.flush()
    _version_alias(db, row, "entity_alias_revoked")
    db.add(AuditEvent(
        tenant_id=tenant_id, tenant_revision=assignment.revision, actor=actor,
        action="entity_alias_revoked", resource_type="entity_alias", resource_id=row.id,
        description=rationale, event_metadata={"entity_id": str(row.entity_id)},
    ))
    return row


def _explicit_alias_relation(quote: str, alias: str, canonical: str) -> bool:
    text = quote.casefold()
    a, c = re.escape(alias.casefold()), re.escape(canonical.casefold())
    patterns = (
        rf"{c}.{{0,40}}\b(?:also known as|aka|goes by|known as)\b.{{0,20}}{a}",
        rf"{a}.{{0,40}}\b(?:also known as|aka|goes by|known as)\b.{{0,20}}{c}",
        rf"{c}\s*\({a}\)",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _version_alias(db: Session, row: EntityAlias, operation: str) -> None:
    assignment = allocate_tenant_revision(db, row.tenant_id, operation)
    prior = db.scalar(select(EntityAliasVersion).where(
        EntityAliasVersion.tenant_id == row.tenant_id,
        EntityAliasVersion.alias_id == row.id,
        EntityAliasVersion.system_revision_to.is_(None),
    ))
    if prior is not None:
        if prior.system_revision_from == assignment.revision:
            raise RuntimeError("Alias changes in one revision must be coalesced")
        close_history_version(db, assignment, "entity_alias", prior.id)
    payload = {
        "tenant_id": str(row.tenant_id), "alias_id": str(row.id),
        "entity_id": str(row.entity_id), "source_entity_id": str(row.source_entity_id) if row.source_entity_id else None,
        "entity_type": row.entity_type, "alias": row.alias, "normalized_alias": row.normalized_alias,
        "status": row.status, "verification_evidence_id": str(row.verification_evidence_id) if row.verification_evidence_id else None,
        "verified_by": row.verified_by, "rationale": row.rationale,
        "version_no": 1 if prior is None else prior.version_no + 1,
        "revision": assignment.revision, "system_timestamp": assignment.system_timestamp,
        "operation_id": str(assignment.operation_id),
    }
    db.add(EntityAliasVersion(
        tenant_id=row.tenant_id, alias_id=row.id, entity_id=row.entity_id,
        source_entity_id=row.source_entity_id, entity_type=row.entity_type,
        alias=row.alias, normalized_alias=row.normalized_alias, status=row.status,
        verification_evidence_id=row.verification_evidence_id, verified_by=row.verified_by,
        rationale=row.rationale, version_no=payload["version_no"],
        system_revision_from=assignment.revision, system_valid_from=assignment.system_timestamp,
        change_operation_id=assignment.operation_id,
        snapshot_hash=hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest(),
    ))
