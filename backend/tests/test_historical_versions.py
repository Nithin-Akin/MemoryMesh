import hashlib
import json
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace

import pytest
from app.api.deps import get_current_tenant
from app.db.session import SessionLocal, engine
from app.main import app
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import (
    ClaimVersion,
    ClaimVersionEvidence,
    ConflictCaseVersion,
    ConflictCaseVersionClaim,
    MemoryDecisionVersion,
    MemoryDecisionVersionEvidence,
    TenantHistoryClock,
    TenantHistoryEvent,
)
from app.models.tenant import Tenant
from app.schemas.conflicts import ConflictDecisionRequest
from app.services.conflict_resolution_service import record_conflict_decision
from app.services.history_version_closure import close_history_version
from app.services.memory_read_service import get_memory_details
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
)
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session


@contextmanager
def versioned_runtime_session():
    with engine.connect() as connection:
        connection.exec_driver_sql("SET ROLE memorymesh_versioned_runtime")
        connection.commit()
        try:
            with Session(bind=connection, expire_on_commit=False) as db:
                yield db
        finally:
            connection.rollback()
            connection.exec_driver_sql("RESET ROLE")
            connection.commit()


def canonical_hash(payload: dict) -> str:
    def encode(value):
        if isinstance(value, datetime):
            return value.astimezone(UTC).isoformat()
        if isinstance(value, uuid.UUID):
            return str(value)
        raise TypeError(type(value).__name__)

    canonical = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=encode,
    ).encode()
    return hashlib.sha256(canonical).hexdigest()


@pytest.fixture
def history_scenario():
    tenant_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    evidence_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Version Test", slug=f"version-{tenant_id.hex}"))
        db.flush()
        assignment = allocate_tenant_revision(db, tenant_id, "initial_claim_created")
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Version Subject",
                normalized_name=f"version-subject-{tenant_id.hex}",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="test",
                content="Version Subject works at Example Corp.",
                occurred_at=None,
                metadata_json={},
            )
        )
        db.flush()
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=subject_id,
            predicate="works_at",
            object_value="Example Corp",
            status="pending",
            confidence=0.8,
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
                quote="Version Subject works at Example Corp.",
                confidence=0.8,
                extraction_metadata={},
            )
        )
        stage_claim_version(db, claim)

    yield SimpleNamespace(
        tenant_id=tenant_id,
        claim_id=claim_id,
        subject_id=subject_id,
        episode_id=episode_id,
        evidence_id=evidence_id,
        initial_assignment=assignment,
    )

    # Immutable history is cleaned up by dropping the isolated disposable DB.


def test_initial_claim_version_and_evidence_attribution(history_scenario):
    with SessionLocal() as db:
        version = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
            )
        )
        links = db.scalars(
            select(ClaimVersionEvidence).where(
                ClaimVersionEvidence.tenant_id == history_scenario.tenant_id,
                ClaimVersionEvidence.claim_version_id == version.id,
            )
        ).all()

    assert version.version_no == 1
    assert version.status == "pending"
    assert version.system_revision_from == history_scenario.initial_assignment.revision
    assert version.system_revision_to is None
    assert version.system_valid_from == history_scenario.initial_assignment.system_timestamp
    assert version.system_valid_to is None
    assert version.valid_from_state == "unknown"
    assert version.valid_to_state == "unknown"
    assert version.scope is None
    assert len(version.snapshot_hash) == 64
    assert [link.evidence_id for link in links] == [history_scenario.evidence_id]

def test_memory_details_preserves_unknown_confidence(history_scenario):
    with SessionLocal.begin() as db:
        allocate_tenant_revision(
            db,
            history_scenario.tenant_id,
            "unknown_confidence_claim_created",
        )

        episode = Episode(
            tenant_id=history_scenario.tenant_id,
            source="test",
            content="Version Subject has an unknown-confidence memory.",
            occurred_at=None,
            metadata_json={},
        )
        db.add(episode)
        db.flush()

        claim = Claim(
            tenant_id=history_scenario.tenant_id,
            subject_entity_id=history_scenario.subject_id,
            predicate="unknown_confidence_test",
            object_value="unknown",
            status="pending",
            confidence=None,
        )
        db.add(claim)
        db.flush()

        evidence = Evidence(
            tenant_id=history_scenario.tenant_id,
            claim_id=claim.id,
            episode_id=episode.id,
            evidence_type="supporting",
            quote="Version Subject has an unknown-confidence memory.",
            confidence=None,
            extraction_metadata={},
        )
        db.add(evidence)
        db.flush()

        stage_claim_version(db, claim)
        claim_id = claim.id

    with SessionLocal() as db:
        result = get_memory_details(
            db,
            history_scenario.tenant_id,
            claim_id,
        )

    assert result is not None
    assert result.claim.confidence is None
    assert len(result.evidence) == 1
    assert result.evidence[0].confidence is None


def test_claim_timeline_endpoint_returns_versioned_state_and_evidence(history_scenario):
    tenant = Tenant(
        id=history_scenario.tenant_id,
        name="Version Test",
        slug=f"version-{history_scenario.tenant_id.hex}",
    )
    prior_override = app.dependency_overrides.get(get_current_tenant)
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        response = TestClient(app).get(
            f"/api/v1/claims/{history_scenario.claim_id}/timeline"
        )
    finally:
        if prior_override is None:
            app.dependency_overrides.pop(get_current_tenant, None)
        else:
            app.dependency_overrides[get_current_tenant] = prior_override
    assert response.status_code == 200
    payload = response.json()
    assert payload["claim_id"] == str(history_scenario.claim_id)
    assert payload["total"] == 1
    assert payload["items"][0]["claim"]["status"] == "pending"
    assert payload["items"][0]["evidence"][0]["evidence_id"] == str(
        history_scenario.evidence_id
    )


def test_claim_snapshot_hash_is_independently_reproducible(history_scenario):
    with SessionLocal() as db:
        version = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
            )
        )
        entity = db.get(Entity, history_scenario.subject_id)
        assert version is not None and entity is not None

    payload = {
        "claim_id": str(version.claim_id),
        "tenant_id": str(version.tenant_id),
        "version_no": version.version_no,
        "tenant_revision": version.system_revision_from,
        "system_valid_from": version.system_valid_from,
        "operation_id": str(version.change_operation_id),
        "subject_entity_id": str(version.subject_entity_id),
        "subject_entity_name": version.subject_entity_name,
        "subject_entity_type": version.subject_entity_type,
        "subject_normalized_name": version.subject_normalized_name,
        "predicate": version.predicate,
        "object_entity_id": None,
        "object_entity_name": None,
        "object_entity_type": None,
        "object_normalized_name": None,
        "object_value": version.object_value,
        "object_data": version.object_data,
        "status": version.status,
        "confidence": "0.800",
        "valid_from_state": version.valid_from_state,
        "valid_from": version.valid_from,
        "valid_to_state": version.valid_to_state,
        "valid_to": version.valid_to,
        "scope": None,
        "scope_normalization_version": None,
        "evidence_ids": [str(history_scenario.evidence_id)],
    }

    assert canonical_hash(payload) == version.snapshot_hash
    assert entity.entity_type == version.subject_entity_type


def test_ordinary_parent_and_evidence_deletes_cannot_erase_history(history_scenario):
    with SessionLocal() as db:
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(delete(Claim).where(Claim.id == history_scenario.claim_id))
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(delete(Evidence).where(Evidence.id == history_scenario.evidence_id))


def test_tenant_clock_and_revision_events_are_immutable(history_scenario):
    with SessionLocal() as db:
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                update(TenantHistoryClock)
                .where(TenantHistoryClock.tenant_id == history_scenario.tenant_id)
                .values(revision=TenantHistoryClock.revision + 10)
            )
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                update(TenantHistoryEvent)
                .where(
                    TenantHistoryEvent.tenant_id == history_scenario.tenant_id,
                    TenantHistoryEvent.revision == history_scenario.initial_assignment.revision,
                )
                .values(operation_type="rewritten")
            )
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                delete(TenantHistoryEvent).where(
                    TenantHistoryEvent.tenant_id == history_scenario.tenant_id
                )
            )
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                delete(TenantHistoryClock).where(
                    TenantHistoryClock.tenant_id == history_scenario.tenant_id
                )
            )


def test_version_payload_update_and_direct_delete_are_rejected(history_scenario):
    with SessionLocal() as db:
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                update(ClaimVersion)
                .where(ClaimVersion.claim_id == history_scenario.claim_id)
                .values(status="accepted")
            )
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(
                delete(ClaimVersion).where(
                    ClaimVersion.claim_id == history_scenario.claim_id
                )
            )


def test_system_interval_must_have_positive_revision_length(history_scenario):
    with pytest.raises(DBAPIError), SessionLocal.begin() as db:
        assignment = allocate_tenant_revision(
            db, history_scenario.tenant_id, "invalid_system_interval"
        )
        claim = Claim(
            tenant_id=history_scenario.tenant_id,
            subject_entity_id=history_scenario.subject_id,
            predicate="system_interval_test",
            object_value="value",
            status="pending",
            confidence=0.5,
        )
        db.add(claim)
        db.flush()
        db.add(
            ClaimVersion(
                tenant_id=history_scenario.tenant_id,
                claim_id=claim.id,
                version_no=1,
                system_revision_from=assignment.revision,
                system_revision_to=assignment.revision,
                system_valid_from=assignment.system_timestamp,
                system_valid_to=assignment.system_timestamp,
                change_operation_id=assignment.operation_id,
                snapshot_hash="a" * 64,
                subject_entity_id=history_scenario.subject_id,
                subject_entity_name="Version Subject",
                predicate=claim.predicate,
                object_value=claim.object_value,
                status="pending",
                confidence=0.5,
                valid_from_state="unknown",
                valid_to_state="unknown",
            )
        )
        db.flush()


def test_overlapping_direct_system_interval_is_rejected(history_scenario):
    with SessionLocal.begin() as db:
        start = allocate_tenant_revision(
            db, history_scenario.tenant_id, "overlap_interval_start"
        )
    with SessionLocal.begin() as db:
        end = allocate_tenant_revision(
            db, history_scenario.tenant_id, "overlap_interval_end"
        )

    with pytest.raises(DBAPIError), SessionLocal.begin() as db:
        db.add(
            ClaimVersion(
                tenant_id=history_scenario.tenant_id,
                claim_id=history_scenario.claim_id,
                version_no=2,
                system_revision_from=start.revision,
                system_revision_to=end.revision,
                system_valid_from=start.system_timestamp,
                system_valid_to=end.system_timestamp,
                change_operation_id=start.operation_id,
                snapshot_hash="b" * 64,
                subject_entity_id=history_scenario.subject_id,
                subject_entity_name="Version Subject",
                subject_entity_type="person",
                subject_normalized_name="version-subject",
                predicate="works_at",
                object_value="Overlapping",
                status="pending",
                confidence=0.5,
                valid_from_state="unknown",
                valid_to_state="unknown",
            )
        )
        db.flush()


def test_concurrent_direct_version_inserts_leave_no_competing_current(history_scenario):
    with SessionLocal.begin() as db:
        claim = Claim(
            tenant_id=history_scenario.tenant_id,
            subject_entity_id=history_scenario.subject_id,
            predicate="concurrent_direct_version_test",
            object_value="initial",
            status="pending",
            confidence=0.5,
        )
        db.add(claim)
        db.flush()
        claim_id = claim.id

    starts = []
    for operation in ("direct_insert_a", "direct_insert_b"):
        with SessionLocal.begin() as db:
            starts.append(
                allocate_tenant_revision(db, history_scenario.tenant_id, operation)
            )
    barrier = Barrier(2)

    def insert_version(assignment, marker):
        try:
            with SessionLocal.begin() as db:
                barrier.wait(timeout=10)
                db.add(
                    ClaimVersion(
                        tenant_id=history_scenario.tenant_id,
                        claim_id=claim_id,
                        version_no=1,
                        system_revision_from=assignment.revision,
                        system_valid_from=assignment.system_timestamp,
                        change_operation_id=assignment.operation_id,
                        snapshot_hash=marker * 64,
                        subject_entity_id=history_scenario.subject_id,
                        subject_entity_name="Version Subject",
                        predicate="works_at",
                        object_value="Concurrent direct insert",
                        status="pending",
                        confidence=0.5,
                        valid_from_state="unknown",
                        valid_to_state="unknown",
                    )
                )
            return True
        except DBAPIError:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                lambda pair: insert_version(*pair),
                zip(starts, ("c", "d"), strict=True),
            )
        )

    assert sum(results) == 1
    with SessionLocal() as db:
        current_count = db.scalar(
            select(func.count(ClaimVersion.id)).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == claim_id,
                ClaimVersion.system_revision_to.is_(None),
            )
        )
    assert current_count == 1


def test_claim_update_preserves_old_half_open_version(history_scenario):
    with SessionLocal.begin() as db:
        assignment = allocate_tenant_revision(db, history_scenario.tenant_id, "claim_accepted")
        claim = db.scalar(
            select(Claim)
            .where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id)
            .with_for_update()
        )
        claim.status = "accepted"
        stage_claim_version(db, claim)

    with SessionLocal() as db:
        versions = db.scalars(
            select(ClaimVersion)
            .where(ClaimVersion.tenant_id == history_scenario.tenant_id, ClaimVersion.claim_id == history_scenario.claim_id)
            .order_by(ClaimVersion.system_revision_from)
        ).all()

    assert [version.status for version in versions] == ["pending", "accepted"]
    assert versions[0].system_revision_to == assignment.revision
    assert versions[0].system_valid_to == assignment.system_timestamp
    assert versions[1].system_revision_from == assignment.revision
    assert versions[1].system_valid_from == assignment.system_timestamp
    assert versions[1].system_revision_to is None
    assert versions[0].snapshot_hash != versions[1].snapshot_hash


def test_restricted_runtime_closes_existing_version(history_scenario):
    with versioned_runtime_session() as db:
        assert db.scalar(text("SELECT current_user")) == "memorymesh_versioned_runtime"
        assert db.scalar(
            text(
                "SELECT has_table_privilege(current_user, "
                "'public.claim_versions', 'UPDATE')"
            )
        ) is False
        assignment = allocate_tenant_revision(
            db, history_scenario.tenant_id, "restricted_claim_update"
        )
        claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == history_scenario.tenant_id,
                Claim.id == history_scenario.claim_id,
            ).with_for_update()
        )
        claim.status = "accepted"
        stage_claim_version(db, claim)
        db.commit()

    with SessionLocal() as db:
        versions = db.scalars(
            select(ClaimVersion)
            .where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
            )
            .order_by(ClaimVersion.system_revision_from)
        ).all()
    assert len(versions) == 2
    assert versions[0].system_revision_to == assignment.revision
    assert versions[0].system_valid_to == assignment.system_timestamp
    assert versions[1].status == "accepted"
    assert versions[1].system_revision_to is None


def test_runtime_cannot_mutate_history_payload_or_close_foreign_tenant_version(
    history_scenario,
):
    foreign_tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            Tenant(
                id=foreign_tenant_id,
                name="Foreign Version Tenant",
                slug=f"foreign-version-{foreign_tenant_id.hex}",
            )
        )
    with SessionLocal() as db:
        version = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
                ClaimVersion.system_revision_to.is_(None),
            )
        )
        version_id = version.id
        original_status = version.status

    with versioned_runtime_session() as db:
        with pytest.raises(DBAPIError) as denied:
            db.execute(
                update(ClaimVersion)
                .where(ClaimVersion.id == version_id)
                .values(status="rejected")
            )
        assert getattr(denied.value.orig, "sqlstate", None) == "42501"
        db.rollback()

        db.begin()
        foreign_assignment = allocate_tenant_revision(
            db, foreign_tenant_id, "foreign_version_close_attempt"
        )
        with pytest.raises(DBAPIError) as cross_tenant:
            close_history_version(db, foreign_assignment, "claim", version_id)
        assert getattr(cross_tenant.value.orig, "sqlstate", None) == "42501"
        db.rollback()

    with SessionLocal() as db:
        version = db.get(ClaimVersion, version_id)
        assert version.status == original_status
        assert version.system_revision_to is None


def test_multiple_changes_in_one_revision_coalesce(history_scenario):
    with SessionLocal.begin() as db:
        assignment = allocate_tenant_revision(db, history_scenario.tenant_id, "multi_edit")
        claim = db.scalar(
            select(Claim)
            .where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id)
            .with_for_update()
        )
        claim.status = "accepted"
        stage_claim_version(db, claim)
        claim.status = "disputed"
        claim.object_value = "Example Corporation"
        stage_claim_version(db, claim)

    with SessionLocal() as db:
        same_revision = db.scalars(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
                ClaimVersion.system_revision_from == assignment.revision,
            )
        ).all()

    assert len(same_revision) == 1
    assert same_revision[0].status == "disputed"
    assert same_revision[0].object_value == "Example Corporation"


def test_rollback_discards_projection_revision_and_staged_version(history_scenario):
    with SessionLocal() as db:
        transaction = db.begin()
        assignment = allocate_tenant_revision(db, history_scenario.tenant_id, "rolled_back_edit")
        claim = db.scalar(
            select(Claim)
            .where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id)
            .with_for_update()
        )
        claim.status = "accepted"
        stage_claim_version(db, claim)
        transaction.rollback()

    with SessionLocal() as db:
        claim = db.scalar(select(Claim).where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id))
        versions = db.scalars(
            select(ClaimVersion).where(ClaimVersion.tenant_id == history_scenario.tenant_id, ClaimVersion.claim_id == history_scenario.claim_id)
        ).all()
        events = db.scalars(
            select(TenantHistoryEvent).where(TenantHistoryEvent.tenant_id == history_scenario.tenant_id)
        ).all()

    assert claim.status == "pending"
    assert len(versions) == 1
    assert [event.revision for event in events] == [history_scenario.initial_assignment.revision]
    assert assignment.revision == history_scenario.initial_assignment.revision + 1


def test_concurrent_claim_updates_leave_one_current_version(history_scenario):
    barrier = Barrier(2)

    def update_claim(status: str) -> None:
        with SessionLocal.begin() as db:
            barrier.wait(timeout=10)
            allocate_tenant_revision(db, history_scenario.tenant_id, f"set_{status}")
            claim = db.scalar(
                select(Claim)
                .where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            claim.status = status
            stage_claim_version(db, claim)

    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(update_claim, ("accepted", "disputed")))

    with SessionLocal() as db:
        versions = db.scalars(
            select(ClaimVersion)
            .where(ClaimVersion.tenant_id == history_scenario.tenant_id, ClaimVersion.claim_id == history_scenario.claim_id)
            .order_by(ClaimVersion.system_revision_from)
        ).all()
        current_count = db.scalar(
            select(func.count(ClaimVersion.id)).where(
                ClaimVersion.tenant_id == history_scenario.tenant_id,
                ClaimVersion.claim_id == history_scenario.claim_id,
                ClaimVersion.system_revision_to.is_(None),
            )
        )

    assert len(versions) == 3
    assert current_count == 1
    assert versions[-1].status in {"accepted", "disputed"}


def test_conflict_and_decision_versions_keep_historical_evidence(history_scenario):
    claim_b_id = uuid.uuid4()
    evidence_b_id = uuid.uuid4()
    case_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        allocate_tenant_revision(db, history_scenario.tenant_id, "conflict_created")
        claim_a = db.scalar(
            select(Claim)
            .where(Claim.tenant_id == history_scenario.tenant_id, Claim.id == history_scenario.claim_id)
            .with_for_update()
        )
        claim_a.status = "disputed"
        claim_b = Claim(
            id=claim_b_id,
            tenant_id=history_scenario.tenant_id,
            subject_entity_id=history_scenario.subject_id,
            predicate="works_at",
            object_value="Other Corp",
            status="disputed",
            confidence=0.7,
        )
        case = ConflictCase(
            id=case_id,
            tenant_id=history_scenario.tenant_id,
            conflict_type="value_mismatch",
            description="Two incompatible employer claims.",
            status="open",
            severity="medium",
            details={"reason": "overlap"},
        )
        db.add_all([claim_b, case])
        db.flush()
        db.add(
            Evidence(
                id=evidence_b_id,
                tenant_id=history_scenario.tenant_id,
                claim_id=claim_b_id,
                episode_id=history_scenario.episode_id,
                evidence_type="supporting",
                quote="Version Subject works at Other Corp.",
                confidence=0.7,
                extraction_metadata={},
            )
        )
        db.execute(
            conflict_case_claims.insert(),
            [
                {"tenant_id": history_scenario.tenant_id, "conflict_case_id": case_id, "claim_id": claim_id}
                for claim_id in (history_scenario.claim_id, claim_b_id)
            ],
        )
        stage_claim_version(db, claim_a)
        stage_claim_version(db, claim_b)
        stage_conflict_case_version(db, case)

    with SessionLocal.begin() as db:
        outcome = record_conflict_decision(
            db,
            history_scenario.tenant_id,
            case_id,
            ConflictDecisionRequest(
                expected_case_version_no=1,
                decision_type="accept",
                selected_claim_id=claim_b_id,
                rationale="Review records a selection for the current workflow.",
                supporting_evidence_ids=[evidence_b_id],
            ),
            "version-test-review",
        )

    with SessionLocal() as db:
        case_versions = db.scalars(
            select(ConflictCaseVersion)
            .where(ConflictCaseVersion.tenant_id == history_scenario.tenant_id, ConflictCaseVersion.conflict_case_id == case_id)
            .order_by(ConflictCaseVersion.system_revision_from)
        ).all()
        case_version_claims = db.scalars(
            select(ConflictCaseVersionClaim).where(
                ConflictCaseVersionClaim.tenant_id == history_scenario.tenant_id,
                ConflictCaseVersionClaim.conflict_case_version_id == case_versions[0].id,
            )
        ).all()
        decision_version = db.scalar(
            select(MemoryDecisionVersion).where(
                MemoryDecisionVersion.tenant_id == history_scenario.tenant_id,
                MemoryDecisionVersion.decision_id == outcome.decision.id,
            )
        )
        decision_evidence = db.scalars(
            select(MemoryDecisionVersionEvidence).where(
                MemoryDecisionVersionEvidence.tenant_id == history_scenario.tenant_id,
                MemoryDecisionVersionEvidence.memory_decision_version_id == decision_version.id,
            )
        ).all()

    assert [item.status for item in case_versions] == ["open", "resolved"]
    assert {item.claim_id for item in case_version_claims} == {history_scenario.claim_id, claim_b_id}
    assert decision_version.selected_claim_id == claim_b_id
    assert decision_version.decision_type == "accept"
    assert decision_version.snapshot_hash != "0" * 64
    assert [item.evidence_id for item in decision_evidence] == [evidence_b_id]

    for case_version in case_versions:
        hash_payload = {
            "tenant_id": str(case_version.tenant_id),
            "conflict_case_id": str(case_version.conflict_case_id),
            "version_no": case_version.version_no,
            "tenant_revision": case_version.system_revision_from,
            "system_valid_from": case_version.system_valid_from,
            "operation_id": str(case_version.change_operation_id),
            "conflict_type": case_version.conflict_type,
            "description": case_version.description,
            "status": case_version.status,
            "severity": case_version.severity,
            "details": case_version.details,
            "associated_claim_ids": case_version.associated_claim_ids,
            "resolved_at": case_version.resolved_at,
        }
        assert canonical_hash(hash_payload) == case_version.snapshot_hash, (
            hash_payload,
            canonical_hash(hash_payload),
            case_version.snapshot_hash,
        )
    assert canonical_hash(
        {
            "tenant_id": str(decision_version.tenant_id),
            "decision_id": str(decision_version.decision_id),
            "version_no": decision_version.version_no,
            "tenant_revision": decision_version.system_revision_from,
            "system_valid_from": decision_version.system_valid_from,
            "operation_id": str(decision_version.change_operation_id),
            "conflict_case_id": str(decision_version.conflict_case_id),
            "selected_claim_id": str(decision_version.selected_claim_id),
            "decision_type": decision_version.decision_type,
            "idempotency_key": decision_version.idempotency_key,
            "rationale": decision_version.rationale,
            "decision_method": decision_version.decision_method,
            "decided_by": decision_version.decided_by,
            "confidence": None,
            "decision_metadata": decision_version.decision_metadata,
            "decided_at": decision_version.decided_at,
            "supporting_evidence_ids": [str(item.evidence_id) for item in decision_evidence],
        }
    ) == decision_version.snapshot_hash

    with SessionLocal() as db:
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(delete(MemoryDecision).where(MemoryDecision.id == outcome.decision.id))
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(delete(ConflictCase).where(ConflictCase.id == case_id))
        with pytest.raises(DBAPIError), db.begin_nested():
            db.execute(delete(Tenant).where(Tenant.id == history_scenario.tenant_id))


def test_conflict_version_json_and_normalized_links_must_agree(history_scenario):
    conflict_id = uuid.uuid4()
    with pytest.raises(DBAPIError), SessionLocal.begin() as db:
        assignment = allocate_tenant_revision(
            db, history_scenario.tenant_id, "mismatched_conflict_snapshot"
        )
        case = ConflictCase(
            id=conflict_id,
            tenant_id=history_scenario.tenant_id,
            conflict_type="review",
            description="Test association consistency.",
            status="open",
            severity="medium",
            details={},
        )
        db.add(case)
        db.flush()
        db.execute(
            conflict_case_claims.insert().values(
                tenant_id=history_scenario.tenant_id,
                conflict_case_id=conflict_id,
                claim_id=history_scenario.claim_id,
            )
        )
        version = ConflictCaseVersion(
            tenant_id=history_scenario.tenant_id,
            conflict_case_id=conflict_id,
            version_no=1,
            system_revision_from=assignment.revision,
            system_valid_from=assignment.system_timestamp,
            change_operation_id=assignment.operation_id,
            snapshot_hash="e" * 64,
            conflict_type="review",
            description="Test association consistency.",
            status="open",
            severity="medium",
            details={},
            associated_claim_ids=[],
        )
        db.add(version)
        db.flush()
        db.add(
            ConflictCaseVersionClaim(
                tenant_id=history_scenario.tenant_id,
                conflict_case_version_id=version.id,
                conflict_case_id=conflict_id,
                claim_id=history_scenario.claim_id,
            )
        )


def test_conflict_version_link_must_be_an_actual_case_member(history_scenario):
    case_id = uuid.uuid4()
    unrelated_claim_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            Claim(
                id=unrelated_claim_id,
                tenant_id=history_scenario.tenant_id,
                subject_entity_id=history_scenario.subject_id,
                predicate="unrelated_link_test",
                object_value="other",
                status="pending",
                confidence=0.5,
            )
        )
        case = ConflictCase(
            id=case_id,
            tenant_id=history_scenario.tenant_id,
            conflict_type="review",
            description="Membership constraint test.",
            status="open",
            severity="medium",
            details={},
        )
        db.add(case)
        db.flush()
        db.execute(
            conflict_case_claims.insert().values(
                tenant_id=history_scenario.tenant_id,
                conflict_case_id=case_id,
                claim_id=history_scenario.claim_id,
            )
        )
        stage_conflict_case_version(db, case)

    with SessionLocal() as db:
        version_id = db.scalar(
            select(ConflictCaseVersion.id).where(
                ConflictCaseVersion.tenant_id == history_scenario.tenant_id,
                ConflictCaseVersion.conflict_case_id == case_id,
            )
        )
        with pytest.raises(DBAPIError), db.begin_nested():
            db.add(
                ConflictCaseVersionClaim(
                    tenant_id=history_scenario.tenant_id,
                    conflict_case_version_id=version_id,
                    conflict_case_id=case_id,
                    claim_id=unrelated_claim_id,
                )
            )
            db.flush()


def test_cross_tenant_claim_version_reference_is_rejected(history_scenario):
    other_tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=other_tenant_id, name="Other", slug=f"other-{other_tenant_id.hex}"))
        db.flush()
        assignment = allocate_tenant_revision(db, other_tenant_id, "invalid_cross_tenant_version")
        with pytest.raises(IntegrityError), db.begin_nested():
            db.add(
                ClaimVersion(
                    id=uuid.uuid4(),
                    tenant_id=other_tenant_id,
                    claim_id=history_scenario.claim_id,
                    version_no=1,
                    system_revision_from=assignment.revision,
                    system_valid_from=assignment.system_timestamp,
                    change_operation_id=assignment.operation_id,
                    snapshot_hash="0" * 64,
                    subject_entity_id=history_scenario.subject_id,
                    subject_entity_name="Version Subject",
                    predicate="works_at",
                    object_value="Example Corp",
                    status="pending",
                    confidence=0.8,
                    valid_from_state="unknown",
                    valid_to_state="unknown",
                )
            )
            db.flush()


def test_invalid_version_valid_time_interval_is_rejected(history_scenario):
    boundary = datetime(2024, 1, 1, tzinfo=UTC)
    with pytest.raises(IntegrityError), SessionLocal.begin() as db:
        assignment = allocate_tenant_revision(db, history_scenario.tenant_id, "invalid_interval")
        unversioned_claim = Claim(
            tenant_id=history_scenario.tenant_id,
            subject_entity_id=history_scenario.subject_id,
            predicate="invalid_interval_test",
            object_value="value",
            status="pending",
            confidence=0.5,
        )
        db.add(unversioned_claim)
        db.flush()
        db.add(
            ClaimVersion(
                id=uuid.uuid4(),
                tenant_id=history_scenario.tenant_id,
                claim_id=unversioned_claim.id,
                version_no=1,
                system_revision_from=assignment.revision,
                system_valid_from=assignment.system_timestamp,
                change_operation_id=assignment.operation_id,
                snapshot_hash="0" * 64,
                subject_entity_id=history_scenario.subject_id,
                subject_entity_name="Version Subject",
                predicate="works_at",
                object_value="Example Corp",
                status="pending",
                confidence=0.8,
                valid_from_state="known",
                valid_from=boundary,
                valid_to_state="known",
                valid_to=boundary,
            )
        )
