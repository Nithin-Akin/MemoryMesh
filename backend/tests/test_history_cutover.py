import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event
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
    ConflictCaseVersion,
    ConflictCaseVersionClaim,
    MemoryDecisionVersion,
)
from app.models.history_cutover import (
    TenantHistoryBaselineManifest,
    TenantHistoryCutover,
)
from app.models.tenant import Tenant
from app.schemas.memory import MemoryQueryRequest
from app.services.history_cutover_service import (
    backfill_tenant_history_batch,
    begin_tenant_history_cutover,
    prepare_tenant_history_baseline,
    unfreeze_tenant_history_writes,
    validate_tenant_history_baseline,
)
from app.services.memory_historical_service import (
    HistoryCutoverUnavailable,
    retrieve_historical_memories,
)
from app.services.versioning_service import stage_claim_version
from fastapi.testclient import TestClient
from sqlalchemy import event, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session


@pytest.fixture
def legacy_tenant_claim():
    tenant_id = uuid.uuid4()
    entity_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    claim_id = uuid.uuid4()
    evidence_id = uuid.uuid4()
    conflict_id = uuid.uuid4()
    decision_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        tenant = Tenant(id=tenant_id, name="Cutover test", slug=f"cutover-{tenant_id.hex}")
        db.add(tenant)
        db.flush()
        db.add(
            Entity(
                id=entity_id,
                tenant_id=tenant_id,
                name="Cutover Subject",
                normalized_name=f"cutover-subject-{tenant_id.hex}",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="legacy-test",
                content="Cutover Subject works for Northstar.",
                metadata_json={},
            )
        )
        db.flush()
        db.add(
            Claim(
                id=claim_id,
                tenant_id=tenant_id,
                subject_entity_id=entity_id,
                predicate="works_for",
                object_value="Northstar",
                status="pending",
                confidence=0.8,
                scope=None,
            )
        )
        db.flush()
        db.add(
            Evidence(
                id=evidence_id,
                tenant_id=tenant_id,
                claim_id=claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote="Cutover Subject works for Northstar.",
                confidence=0.8,
                extraction_metadata={},
            )
        )
        db.add(
            ConflictCase(
                id=conflict_id,
                tenant_id=tenant_id,
                conflict_type="scope_ambiguity",
                description="Legacy review case",
                status="open",
                severity="medium",
                details={},
            )
        )
        db.flush()
        db.execute(
            conflict_case_claims.insert().values(
                tenant_id=tenant_id,
                conflict_case_id=conflict_id,
                claim_id=claim_id,
            )
        )
        db.add(
            MemoryDecision(
                id=decision_id,
                tenant_id=tenant_id,
                conflict_case_id=conflict_id,
                selected_claim_id=claim_id,
                decision_type="accept",
                idempotency_key=f"decision-{decision_id.hex}",
                rationale="Legacy decision snapshot",
                decision_method="reviewer",
                decided_by="legacy-reviewer",
                decision_metadata={},
            )
        )
    return SimpleNamespace(
        tenant_id=tenant_id,
        claim_id=claim_id,
        conflict_id=conflict_id,
        decision_id=decision_id,
    )


def _assert_projection_write_fenced(claim_id):
    with SessionLocal() as db:
        with pytest.raises(DBAPIError, match="fenced"):
            db.execute(
                update(Claim)
                .where(Claim.id == claim_id)
                .values(object_value="should not commit")
            )
            db.commit()
        db.rollback()


def test_baseline_cutover_is_fenced_resumable_and_explicitly_unfrozen(
    legacy_tenant_claim,
):
    tenant_id = legacy_tenant_claim.tenant_id
    claim_id = legacy_tenant_claim.claim_id
    with SessionLocal.begin() as db:
        assert db.scalar(select(ClaimVersion.id).where(ClaimVersion.claim_id == claim_id)) is None
        begin_tenant_history_cutover(db, tenant_id)

    tenant = Tenant(id=tenant_id, name="Cutover test", slug=f"cutover-{tenant_id.hex}")
    prior_override = app.dependency_overrides.get(get_current_tenant)
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        client = TestClient(app)
        response = client.post(
            "/api/v1/ingestions", json={"content": "This request must be paused"}
        )
        history_response = client.get(f"/api/v1/claims/{claim_id}/timeline")
    finally:
        if prior_override is None:
            app.dependency_overrides.pop(get_current_tenant, None)
        else:
            app.dependency_overrides[get_current_tenant] = prior_override
    assert response.status_code == 503
    assert history_response.status_code == 503

    _assert_projection_write_fenced(claim_id)

    with SessionLocal.begin() as db:
        gate = prepare_tenant_history_baseline(db, tenant_id)
        assert gate.status == "backfilling"
        assert gate.manifest_count == 3

    # A failed batch transaction rolls back both the version and checkpoint.
    failed_batch = SessionLocal()
    assert backfill_tenant_history_batch(failed_batch, tenant_id, batch_size=1) == 1
    failed_batch.rollback()
    failed_batch.close()
    with SessionLocal() as db:
        manifest = db.get(TenantHistoryBaselineManifest, (tenant_id, "claim", claim_id))
        assert manifest is not None and manifest.processed_at is None
        assert db.scalar(
            select(ClaimVersion.id).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id == claim_id,
            )
        ) is None

    with SessionLocal.begin() as db:
        assert backfill_tenant_history_batch(db, tenant_id, batch_size=1) == 1
    with SessionLocal.begin() as db:
        assert backfill_tenant_history_batch(db, tenant_id, batch_size=1) == 1
    with SessionLocal.begin() as db:
        assert backfill_tenant_history_batch(db, tenant_id, batch_size=1) == 1
    with SessionLocal.begin() as db:
        assert backfill_tenant_history_batch(db, tenant_id, batch_size=1) == 0
        baseline = validate_tenant_history_baseline(db, tenant_id)
        assert baseline.status == "ready"

    # The gate remains closed between validation and an explicit operator action.
    _assert_projection_write_fenced(claim_id)
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection,
        Session(bind=connection) as snapshot_db,
        snapshot_db.begin(),
        pytest.raises(HistoryCutoverUnavailable, match="paused"),
    ):
        retrieve_historical_memories(
            snapshot_db, tenant_id, MemoryQueryRequest(query="Northstar", limit=10)
        )

    with SessionLocal.begin() as db:
        gate = unfreeze_tenant_history_writes(db, tenant_id)
        assert gate.status == "active"

    unversioned_write = SessionLocal()
    with pytest.raises(DBAPIError, match="revision allocated in this transaction"):
        unversioned_write.execute(
            update(Claim)
            .where(Claim.tenant_id == tenant_id, Claim.id == claim_id)
            .values(status="accepted")
        )
        unversioned_write.commit()
    unversioned_write.rollback()
    unversioned_write.close()

    with SessionLocal.begin() as db:
        claim = db.scalar(select(Claim).where(Claim.tenant_id == tenant_id, Claim.id == claim_id))
        assert claim is not None
        claim.status = "accepted"
        stage_claim_version(db, claim)
    with SessionLocal() as db:
        versions = db.scalars(
            select(ClaimVersion)
            .where(ClaimVersion.tenant_id == tenant_id, ClaimVersion.claim_id == claim_id)
            .order_by(ClaimVersion.version_no)
        ).all()
        assert len(versions) == 2
        assert versions[0].scope is None
        assert versions[0].valid_from_state == "unknown"
        assert versions[0].valid_to_state == "unknown"
        assert versions[0].system_revision_to == versions[1].system_revision_from
        assert versions[1].status == "accepted"

        conflict_version = db.scalar(
            select(ConflictCaseVersion).where(
                ConflictCaseVersion.tenant_id == tenant_id,
                ConflictCaseVersion.conflict_case_id == legacy_tenant_claim.conflict_id,
            )
        )
        decision_version = db.scalar(
            select(MemoryDecisionVersion).where(
                MemoryDecisionVersion.tenant_id == tenant_id,
                MemoryDecisionVersion.decision_id == legacy_tenant_claim.decision_id,
            )
        )
        conflict_links = db.scalars(
            select(ConflictCaseVersionClaim).where(
                ConflictCaseVersionClaim.tenant_id == tenant_id,
                ConflictCaseVersionClaim.conflict_case_version_id == conflict_version.id,
            )
        ).all()
        assert conflict_version.status == "open"
        assert decision_version.decision_type == "accept"
        assert [link.claim_id for link in conflict_links] == [claim_id]


def test_manifest_source_mutation_after_fence_fails_closed(legacy_tenant_claim):
    tenant_id = legacy_tenant_claim.tenant_id
    claim_id = legacy_tenant_claim.claim_id
    with SessionLocal.begin() as db:
        begin_tenant_history_cutover(db, tenant_id)
        prepare_tenant_history_baseline(db, tenant_id)

    _assert_projection_write_fenced(claim_id)

    with SessionLocal() as db:
        gate = db.get(TenantHistoryCutover, tenant_id)
        assert gate is not None and gate.status == "backfilling"
        manifest = db.get(TenantHistoryBaselineManifest, (tenant_id, "claim", claim_id))
        assert manifest is not None and len(manifest.source_sha256) == 64


def test_cutover_waits_for_in_flight_projection_writer_and_includes_its_commit(
    legacy_tenant_claim,
):
    tenant_id = legacy_tenant_claim.tenant_id
    claim_id = legacy_tenant_claim.claim_id
    writer = SessionLocal()
    writer.execute(
        update(Claim)
        .where(Claim.tenant_id == tenant_id, Claim.id == claim_id)
        .values(object_value="Committed before baseline fence")
    )

    cutover_lock_attempted = Event()

    def observe_cutover_lock(_connection, _cursor, statement, _parameters, _context, _many):
        if "tenant_history_cutovers" in statement and "FOR UPDATE" in statement:
            cutover_lock_attempted.set()

    event.listen(engine, "before_cursor_execute", observe_cutover_lock)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(_begin_cutover_in_own_transaction, tenant_id)
            assert cutover_lock_attempted.wait(timeout=5)
            # The active writer still holds the gate's FOR SHARE lock. Its
            # commit must finish before begin can close the gate.
            writer.commit()
            gate_status = future.result(timeout=5)
    finally:
        writer.rollback()
        writer.close()
        event.remove(engine, "before_cursor_execute", observe_cutover_lock)

    assert gate_status == "fenced"
    with SessionLocal.begin() as db:
        prepare_tenant_history_baseline(db, tenant_id)
        backfill_tenant_history_batch(db, tenant_id, batch_size=100)
    with SessionLocal() as db:
        baseline_version = db.scalar(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == tenant_id,
                ClaimVersion.claim_id == claim_id,
            )
        )
        assert baseline_version is not None
        assert baseline_version.object_value == "Committed before baseline fence"


def _begin_cutover_in_own_transaction(tenant_id):
    with SessionLocal.begin() as db:
        return begin_tenant_history_cutover(db, tenant_id).status

