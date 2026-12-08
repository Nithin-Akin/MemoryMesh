import hashlib
import json
import uuid
from dataclasses import dataclass

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.schemas.structured_ingestion import StructuredMemoryIngestionRequest
from app.services.extraction_service import (
    UnverifiableEvidence,
    _resolve_entity,
    _verify_evidence,
)
from app.services.reconciliation_policy import normalize_predicate
from app.services.reconciliation_service import reconcile_new_claims
from app.services.scope_policy import SCOPE_NORMALIZATION_VERSION
from app.services.tenant_history import allocate_tenant_revision


@dataclass(frozen=True)
class StructuredMemoryIngestionOutcome:
    episode: Episode
    claim_ids: list[uuid.UUID]
    created: bool
    replayed: bool


def ingest_structured_memory(
    db: Session,
    tenant: Tenant,
    payload: StructuredMemoryIngestionRequest,
    actor: str,
) -> StructuredMemoryIngestionOutcome:
    """Persist a structured assertion batch and its verbatim source atomically."""
    request_hash = _request_hash(payload)
    prior_episode = db.scalar(
        select(Episode).where(
            Episode.tenant_id == tenant.id,
            Episode.idempotency_key == payload.idempotency_key,
        )
    )
    if prior_episode is not None:
        return _replay(db, tenant, prior_episode, request_hash)

    assignment = allocate_tenant_revision(db, tenant.id, "structured_memory_ingested")
    episode = Episode(
        tenant_id=tenant.id,
        source=payload.source_type,
        external_id=payload.source_ref,
        idempotency_key=payload.idempotency_key,
        content=payload.content,
        occurred_at=payload.occurred_at,
        metadata_json=payload.metadata,
    )
    db.add(episode)
    db.flush()
    claim_ids: list[uuid.UUID] = []
    new_claims = []
    entity_cache: dict[tuple[str, str], uuid.UUID] = {}
    for extracted in payload.claims:
        try:
            _verify_evidence(extracted, payload.content)
        except UnverifiableEvidence as error:
            raise HTTPException(
                status_code=422,
                detail="Structured evidence quote must match the original content exactly",
            ) from error
        subject_id = _resolve_entity(
            db,
            tenant.id,
            extracted.subject_name,
            extracted.subject_type,
            entity_cache,
        )
        object_entity_id = None
        object_value = None
        object_data = None
        if extracted.object_entity_name is not None:
            object_entity_id = _resolve_entity(
                db,
                tenant.id,
                extracted.object_entity_name,
                extracted.object_entity_type,
                entity_cache,
            )
        elif isinstance(extracted.object_value, str):
            object_value = extracted.object_value
        else:
            object_data = extracted.object_value

        confidence = None if extracted.confidence is None else round(extracted.confidence, 3)
        claim = Claim(
            tenant_id=tenant.id,
            subject_entity_id=subject_id,
            subject_text=extracted.subject_name,
            predicate=normalize_predicate(extracted.predicate),
            object_entity_id=object_entity_id,
            object_text=extracted.object_entity_name,
            object_value=object_value,
            object_data=object_data,
            status="pending",
            confidence=confidence,
            valid_from=extracted.valid_from,
            valid_to=extracted.valid_to,
            scope=extracted.scope,
            scope_normalization_version=(
                SCOPE_NORMALIZATION_VERSION if extracted.scope is not None else None
            ),
        )
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                tenant_id=tenant.id,
                claim_id=claim.id,
                episode_id=episode.id,
                evidence_type="supporting",
                quote=extracted.supporting_quote,
                confidence=confidence,
                extraction_metadata={"provider": "structured_input", "model_name": None},
            )
        )
        claim_ids.append(claim.id)
        new_claims.append(claim)

    reconcile_new_claims(db, tenant.id, new_claims)
    db.add(
        AuditEvent(
            tenant_id=tenant.id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="structured_memory_ingestion_completed",
            resource_type="episode",
            resource_id=episode.id,
            description="Structured claims ingested with source evidence",
            event_metadata={
                "request_hash": request_hash,
                "tenant_revision": assignment.revision,
                "claim_ids": [str(item) for item in claim_ids],
            },
        )
    )
    db.add(
        AuditEvent(
            tenant_id=tenant.id,
            tenant_revision=assignment.revision,
            actor=actor,
            action="episode_extraction_completed",
            resource_type="episode",
            resource_id=episode.id,
            description="Structured claims were persisted without provider extraction",
            event_metadata={
                "status": "completed",
                "tenant_revision": assignment.revision,
                "claim_count": len(claim_ids),
                "provider": "structured_input",
            },
        )
    )
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raced_episode = db.scalar(
            select(Episode).where(
                Episode.tenant_id == tenant.id,
                Episode.idempotency_key == payload.idempotency_key,
            )
        )
        if raced_episode is None:
            raise
        return _replay(db, tenant, raced_episode, request_hash)
    db.refresh(episode)
    return StructuredMemoryIngestionOutcome(episode, claim_ids, True, False)


def _replay(db, tenant, episode, request_hash):
    event = db.scalar(
        select(AuditEvent).where(
            AuditEvent.tenant_id == tenant.id,
            AuditEvent.resource_id == episode.id,
            AuditEvent.action == "structured_memory_ingestion_completed",
        )
    )
    if event is None or event.event_metadata.get("request_hash") != request_hash:
        raise HTTPException(status_code=409, detail="Idempotency key was used for a different request")
    allocate_tenant_revision(db, tenant.id, "structured_memory_replay")
    db.commit()
    claim_ids = [uuid.UUID(value) for value in event.event_metadata["claim_ids"]]
    return StructuredMemoryIngestionOutcome(episode, claim_ids, False, True)


def _request_hash(payload):
    serialized = json.dumps(
        payload.model_dump(mode="json", exclude={"idempotency_key"}),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
