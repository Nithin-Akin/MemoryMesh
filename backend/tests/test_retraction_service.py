import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from app.db.session import SessionLocal
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import ClaimVersion, TenantHistoryClock
from app.models.retraction import ClaimRetraction, ClaimRetractionEvidence
from app.models.tenant import Tenant
from app.schemas.retraction import ClaimRetractionRequest
from app.services.retraction_service import (
    ClaimHistoryUnavailable,
    ClaimRetractionConflict,
    retract_claim,
)
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import stage_claim_version
from sqlalchemy import select


@pytest.fixture
def retractable_claim():
    tenant_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    evidence_id = uuid.uuid4()
    valid_from = datetime(2024, 1, 1, tzinfo=UTC)
    valid_to = datetime(2025, 1, 1, tzinfo=UTC)
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Retraction", slug=f"retract-{tenant_id.hex}"))
        db.flush()
        db.add(
            Entity(
                id=entity_id,
                tenant_id=tenant_id,
                name="Riley",
                normalized_name="riley",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="test",
                content="Riley works at Acme.",
                occurred_at=None,
                metadata_json={},
            )
        )
        db.flush()
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=entity_id,
            predicate="works_at",
            object_value="Acme",
            status="pending",
            confidence=0.8,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                id=evidence_id,
                tenant_id=tenant_id,
                claim_id=claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote="Riley works at Acme.",
                confidence=0.8,
                extraction_metadata={},
            )
        )
        allocate_tenant_revision(db, tenant_id, "claim_created")
        stage_claim_version(db, claim)
    yield SimpleNamespace(
        tenant_id=tenant_id,
        claim_id=claim_id,
        evidence_id=evidence_id,
        episode_id=episode_id,
        valid_from=valid_from,
        valid_to=valid_to,
    )


def request(**overrides):
    values = {
        "expected_version_no": 1,
        "reason_code": "source_correction",
        "rationale": "The source owner corrected this assertion.",
        "supporting_evidence_ids": [],
    }
    values.update(overrides)
    return ClaimRetractionRequest.model_validate(values)


def test_retraction_appends_history_and_preserves_valid_time_and_evidence(retractable_claim):
    with SessionLocal.begin() as db:
        outcome = retract_claim(
            db,
            retractable_claim.tenant_id,
            retractable_claim.claim_id,
            request(supporting_evidence_ids=[retractable_claim.evidence_id]),
            "retract-once",
            "user-42",
        )

    with SessionLocal() as db:
        claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == retractable_claim.tenant_id,
                Claim.id == retractable_claim.claim_id,
            )
        )
        versions = db.scalars(
            select(ClaimVersion)
            .where(
                ClaimVersion.tenant_id == retractable_claim.tenant_id,
                ClaimVersion.claim_id == retractable_claim.claim_id,
            )
            .order_by(ClaimVersion.version_no)
        ).all()
        links = db.scalars(
            select(ClaimRetractionEvidence).where(
                ClaimRetractionEvidence.tenant_id == retractable_claim.tenant_id
            )
        ).all()
        audit = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == retractable_claim.tenant_id,
                AuditEvent.action == "claim_retracted",
            )
        )

    assert outcome.replayed is False
    assert claim.status == "retracted"
    assert (claim.valid_from, claim.valid_to) == (
        retractable_claim.valid_from,
        retractable_claim.valid_to,
    )
    assert [version.status for version in versions] == ["pending", "retracted"]
    assert versions[0].system_revision_to == versions[1].system_revision_from
    assert [link.evidence_id for link in links] == [retractable_claim.evidence_id]
    assert audit.actor == "user-42"
    assert outcome.retraction.reason_code == "source_correction"


def test_retraction_idempotency_replays_without_duplicate_state_transition(retractable_claim):
    payload = request()
    with SessionLocal.begin() as db:
        first = retract_claim(
            db, retractable_claim.tenant_id, retractable_claim.claim_id,
            payload, "same-key", "user-42",
        )
    with SessionLocal.begin() as db:
        second = retract_claim(
            db, retractable_claim.tenant_id, retractable_claim.claim_id,
            payload, "same-key", "user-42",
        )

    with SessionLocal() as db:
        retractions = db.scalars(
            select(ClaimRetraction).where(
                ClaimRetraction.tenant_id == retractable_claim.tenant_id
            )
        ).all()
        versions = db.scalars(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == retractable_claim.tenant_id,
                ClaimVersion.claim_id == retractable_claim.claim_id,
            )
        ).all()
        clock = db.get(TenantHistoryClock, retractable_claim.tenant_id)

    assert first.retraction.id == second.retraction.id
    assert second.replayed is True
    assert len(retractions) == 1
    assert len(versions) == 2
    assert clock.revision == 3  # initial, retraction, successful idempotent replay


def test_retraction_rejects_stale_version_and_foreign_evidence(retractable_claim):
    with pytest.raises(ClaimRetractionConflict), SessionLocal.begin() as db:
        retract_claim(
            db, retractable_claim.tenant_id, retractable_claim.claim_id,
            request(expected_version_no=99), "stale", "user-42",
        )

    with SessionLocal() as db:
        assert db.get(Claim, retractable_claim.claim_id).status == "pending"

    with SessionLocal.begin() as db:
        source_claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == retractable_claim.tenant_id,
                Claim.id == retractable_claim.claim_id,
            )
        )
        other_claim = Claim(
            tenant_id=retractable_claim.tenant_id,
            subject_entity_id=source_claim.subject_entity_id,
            predicate="works_at",
            object_value="Other Corp",
            status="pending",
            confidence=0.5,
        )
        db.add(other_claim)
        db.flush()
        other_evidence = Evidence(
            tenant_id=retractable_claim.tenant_id,
            claim_id=other_claim.id,
            episode_id=retractable_claim.episode_id,
            evidence_type="supporting",
            quote="Riley works at Other Corp.",
            confidence=0.5,
            extraction_metadata={},
        )
        db.add(other_evidence)
        db.flush()
        other_evidence_id = other_evidence.id

    with pytest.raises(ClaimRetractionConflict), SessionLocal.begin() as db:
        retract_claim(
            db,
            retractable_claim.tenant_id,
            retractable_claim.claim_id,
            request(supporting_evidence_ids=[other_evidence_id]),
            "foreign-evidence",
            "user-42",
        )


def test_legacy_claim_without_version_baseline_cannot_be_retracted(retractable_claim):
    with SessionLocal.begin() as db:
        legacy = Claim(
            tenant_id=retractable_claim.tenant_id,
            subject_entity_id=db.scalar(
                select(Claim.subject_entity_id).where(
                    Claim.tenant_id == retractable_claim.tenant_id,
                    Claim.id == retractable_claim.claim_id,
                )
            ),
            predicate="legacy_fact",
            object_value="uncertain",
            status="pending",
            confidence=0.5,
        )
        db.add(legacy)
        db.flush()
        legacy_id = legacy.id

    with pytest.raises(ClaimHistoryUnavailable), SessionLocal.begin() as db:
        retract_claim(
            db, retractable_claim.tenant_id, legacy_id,
            request(), "legacy", "user-42",
        )


def test_idempotency_key_cannot_be_reused_with_different_payload(retractable_claim):
    with SessionLocal.begin() as db:
        retract_claim(
            db, retractable_claim.tenant_id, retractable_claim.claim_id,
            request(), "same-key", "user-42",
        )
    with pytest.raises(ClaimRetractionConflict), SessionLocal.begin() as db:
        retract_claim(
            db, retractable_claim.tenant_id, retractable_claim.claim_id,
            request(reason_code="source_withdrawal"), "same-key", "user-42",
        )
