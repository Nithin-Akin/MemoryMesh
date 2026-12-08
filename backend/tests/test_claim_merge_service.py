import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier
from types import SimpleNamespace

import pytest
from app.db.session import SessionLocal, engine
from app.models.claim import Claim
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import ClaimVersion
from app.models.merge import (
    ClaimEvidenceAttribution,
    ClaimLineageEvent,
    ClaimMergeOperation,
)
from app.models.tenant import Tenant
from app.schemas.memory import MemoryQueryRequest
from app.schemas.merge import ClaimMergeRequest
from app.services.claim_merge_service import (
    ClaimMergeNotFound,
    merge_claims,
    reverse_claim_merge,
)
from app.services.memory_historical_service import retrieve_historical_memories
from app.services.memory_retrieval_service import retrieve_memories
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import stage_claim_version
from sqlalchemy import func, select


@pytest.fixture
def exact_duplicate_pair():
    tenant_id = uuid.uuid4()
    subject_id = uuid.uuid4()
    episode_ids = [uuid.uuid4(), uuid.uuid4()]
    claim_ids = [uuid.uuid4(), uuid.uuid4()]
    evidence_ids = [uuid.uuid4(), uuid.uuid4()]
    valid_from = datetime(2024, 1, 1, tzinfo=UTC)
    valid_to = datetime(2025, 1, 1, tzinfo=UTC)
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Merge test", slug=f"merge-{tenant_id.hex}"))
        db.flush()
        allocate_tenant_revision(db, tenant_id, "duplicate_claims_created")
        db.add(
            Entity(
                id=subject_id,
                tenant_id=tenant_id,
                name="Merge Subject",
                normalized_name="merge subject",
                entity_type="person",
                metadata_json={},
            )
        )
        db.add_all(
            [
                Episode(
                    id=episode_ids[0], tenant_id=tenant_id, source="test",
                    content="Merge Subject works at Acme.", metadata_json={},
                ),
                Episode(
                    id=episode_ids[1], tenant_id=tenant_id, source="test",
                    content="Merge Subject works at ACME.", metadata_json={},
                ),
            ]
        )
        db.flush()
        claims = [
            Claim(
                id=claim_ids[0], tenant_id=tenant_id, subject_entity_id=subject_id,
                predicate="works_at", object_value="Acme", status="pending",
                confidence=0.8, valid_from=valid_from, valid_to=valid_to,
                scope={}, scope_normalization_version="scope-v1",
            ),
            Claim(
                id=claim_ids[1], tenant_id=tenant_id, subject_entity_id=subject_id,
                predicate=" WORKS   AT ", object_value="  ACME  ", status="accepted",
                confidence=0.7, valid_from=valid_from, valid_to=valid_to,
                scope={}, scope_normalization_version="scope-v1",
            ),
        ]
        db.add_all(claims)
        db.flush()
        for index, claim in enumerate(claims):
            db.add(
                Evidence(
                    id=evidence_ids[index], tenant_id=tenant_id, claim_id=claim.id,
                    episode_id=episode_ids[index], evidence_type="supporting",
                    quote=f"Merge Subject works at {'Acme' if index == 0 else 'ACME'}.",
                    confidence=0.9, extraction_metadata={},
                )
            )
            stage_claim_version(db, claim)
    return SimpleNamespace(
        tenant_id=tenant_id,
        claim_ids=claim_ids,
        evidence_ids=evidence_ids,
        valid_from=valid_from,
        valid_to=valid_to,
    )


def merge(data, *, key="merge-key"):
    with SessionLocal() as db, db.begin():
        return merge_claims(
            db,
            data.tenant_id,
            ClaimMergeRequest(claim_ids=data.claim_ids, reason="Exact duplicate assertion."),
            key,
            "reviewer-1",
        )


def test_exact_duplicate_merge_preserves_sources_versions_and_evidence(exact_duplicate_pair):
    data = exact_duplicate_pair
    outcome = merge(data)
    assert outcome.operation.status == "completed"
    assert outcome.operation.operation_kind == "merge"
    canonical_id = outcome.operation.canonical_claim_id
    assert canonical_id in data.claim_ids
    source_id = next(item for item in data.claim_ids if item != canonical_id)

    with SessionLocal() as db:
        claims = {
            item.id: item
            for item in db.scalars(
                select(Claim).where(Claim.tenant_id == data.tenant_id)
            ).all()
        }
        versions = db.scalars(
            select(ClaimVersion).where(
                ClaimVersion.tenant_id == data.tenant_id,
                ClaimVersion.claim_id == source_id,
            ).order_by(ClaimVersion.version_no)
        ).all()
        attributions = db.scalars(
            select(ClaimEvidenceAttribution).where(
                ClaimEvidenceAttribution.tenant_id == data.tenant_id,
                ClaimEvidenceAttribution.merge_operation_id == outcome.operation.id,
            )
        ).all()
        lineage = db.scalar(
            select(ClaimLineageEvent).where(
                ClaimLineageEvent.tenant_id == data.tenant_id,
                ClaimLineageEvent.merge_operation_id == outcome.operation.id,
            )
        )
        source_evidence = db.scalars(
            select(Evidence).where(
                Evidence.tenant_id == data.tenant_id,
                Evidence.claim_id == source_id,
            )
        ).all()

    assert claims[source_id].status == "merged"
    assert claims[canonical_id].status in {"pending", "accepted"}
    assert versions[0].system_revision_to == versions[1].system_revision_from
    assert lineage.prior_status in {"pending", "accepted"}
    assert [item.status for item in versions] == [lineage.prior_status, "merged"]
    assert len(source_evidence) == 1
    assert len(attributions) == 1
    assert attributions[0].source_claim_id == source_id
    assert attributions[0].canonical_claim_id == canonical_id
    assert attributions[0].evidence_id in data.evidence_ids
    assert attributions[0].system_revision_to is None

    replay = merge(data)
    assert replay.operation.id == outcome.operation.id
    assert replay.replayed


def test_merge_reversal_restores_prior_claim_state_and_closes_attribution(exact_duplicate_pair):
    data = exact_duplicate_pair
    merge_result = merge(data, key="merge-to-reverse")
    canonical_id = merge_result.operation.canonical_claim_id
    source_id = next(item for item in data.claim_ids if item != canonical_id)
    result = None
    with SessionLocal() as db, db.begin():
        result = reverse_claim_merge(
            db,
            data.tenant_id,
            merge_result.operation.id,
            "reverse-1",
            "Separate the two source assertions after review.",
            "reviewer-1",
        )
    assert result.operation.status == "completed"
    with SessionLocal() as db:
        source = db.scalar(
            select(Claim).where(Claim.tenant_id == data.tenant_id, Claim.id == source_id)
        )
        versions = db.scalars(
            select(ClaimVersion)
            .where(ClaimVersion.tenant_id == data.tenant_id, ClaimVersion.claim_id == source_id)
            .order_by(ClaimVersion.version_no)
        ).all()
        attribution = db.scalar(
            select(ClaimEvidenceAttribution).where(
                ClaimEvidenceAttribution.tenant_id == data.tenant_id,
                ClaimEvidenceAttribution.merge_operation_id == merge_result.operation.id,
            )
        )
        reverse_event = db.scalar(
            select(ClaimLineageEvent).where(
                ClaimLineageEvent.tenant_id == data.tenant_id,
                ClaimLineageEvent.merge_operation_id == merge_result.operation.id,
                ClaimLineageEvent.action == "merge_reversed",
            )
        )
    assert source.status == reverse_event.prior_status
    assert [item.status for item in versions] == [
        reverse_event.prior_status,
        "merged",
        reverse_event.prior_status,
    ]
    assert attribution.system_revision_to == result.operation.tenant_revision
    assert reverse_event is not None
    assert reverse_event.reason == "Separate the two source assertions after review."

    replay = None
    with SessionLocal() as db, db.begin():
        replay = reverse_claim_merge(
            db,
            data.tenant_id,
            merge_result.operation.id,
            "reverse-1",
            "Separate the two source assertions after review.",
            "reviewer-1",
        )
    assert replay.operation.id == result.operation.id
    assert replay.replayed


def test_nonidentical_candidates_are_recorded_for_review_without_mutation(exact_duplicate_pair):
    data = exact_duplicate_pair
    with SessionLocal.begin() as db:
        claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == data.tenant_id,
                Claim.id == data.claim_ids[1],
            )
        )
        claim.valid_to = datetime(2025, 2, 1, tzinfo=UTC)
        stage_claim_version(db, claim)
    outcome = merge(data, key="review-key")
    assert outcome.operation.status == "review_required"
    assert "exact normalized identity" in outcome.operation.outcome_reason
    with SessionLocal() as db:
        statuses = db.scalars(
            select(Claim.status).where(
                Claim.tenant_id == data.tenant_id,
                Claim.id.in_(data.claim_ids),
            )
        ).all()
    assert "merged" not in statuses


def test_later_duplicate_joins_the_existing_canonical_root(exact_duplicate_pair):
    data = exact_duplicate_pair
    first = merge(data, key="first-root-merge")
    canonical_id = first.operation.canonical_claim_id
    new_claim_id = uuid.uuid4()
    episode_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        allocate_tenant_revision(db, data.tenant_id, "later_duplicate_created")
        canonical = db.scalar(
            select(Claim).where(
                Claim.tenant_id == data.tenant_id,
                Claim.id == canonical_id,
            )
        )
        db.add(
            Episode(
                id=episode_id,
                tenant_id=data.tenant_id,
                source="test",
                content="Merge Subject works at Acme.",
                metadata_json={},
            )
        )
        db.flush()
        duplicate = Claim(
            id=new_claim_id,
            tenant_id=data.tenant_id,
            subject_entity_id=canonical.subject_entity_id,
            predicate=canonical.predicate,
            object_value=canonical.object_value,
            status="pending",
            confidence=0.9,
            valid_from=data.valid_from,
            valid_to=data.valid_to,
            scope={},
            scope_normalization_version="scope-v1",
        )
        db.add(duplicate)
        db.flush()
        db.add(
            Evidence(
                tenant_id=data.tenant_id,
                claim_id=new_claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote="Merge Subject works at Acme.",
                confidence=0.9,
                extraction_metadata={},
            )
        )
        stage_claim_version(db, duplicate)

    with SessionLocal() as db, db.begin():
        second = merge_claims(
            db,
            data.tenant_id,
            ClaimMergeRequest(
                claim_ids=[canonical_id, new_claim_id],
                reason="Attach a later exact duplicate to the canonical claim.",
            ),
            "second-root-merge",
            "reviewer-1",
        )

    assert second.operation.status == "completed"
    assert second.operation.canonical_claim_id == canonical_id
    with SessionLocal() as db:
        source = db.scalar(
            select(Claim).where(
                Claim.tenant_id == data.tenant_id,
                Claim.id == new_claim_id,
            )
        )
        lineage = db.scalar(
            select(ClaimLineageEvent).where(
                ClaimLineageEvent.tenant_id == data.tenant_id,
                ClaimLineageEvent.source_claim_id == new_claim_id,
            )
        )
        active_roots = db.scalars(
            select(ClaimLineageEvent.canonical_claim_id)
            .where(
                ClaimLineageEvent.tenant_id == data.tenant_id,
                ClaimLineageEvent.action == "merged_into",
                ClaimLineageEvent.canonical_claim_id.in_(data.claim_ids + [new_claim_id]),
            )
        ).all()
    assert source.status == "merged"
    assert lineage.canonical_claim_id == canonical_id
    assert set(active_roots) == {canonical_id}


def test_merge_is_tenant_scoped(exact_duplicate_pair):
    data = exact_duplicate_pair
    tenant_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Foreign tenant", slug=f"foreign-{tenant_id.hex}"))
    with pytest.raises(ClaimMergeNotFound), SessionLocal.begin() as db:
        db.flush()
        try:
            merge_claims(
                db,
                tenant_id,
                ClaimMergeRequest(claim_ids=data.claim_ids, reason="wrong tenant"),
                "foreign-key",
                "reviewer-1",
            )
        except ClaimMergeNotFound:
            db.rollback()
            raise


def test_concurrent_same_key_merge_is_idempotent(exact_duplicate_pair):
    data = exact_duplicate_pair
    barrier = Barrier(2)

    def run_merge(_):
        with SessionLocal() as db, db.begin():
            barrier.wait(timeout=10)
            return merge_claims(
                db,
                data.tenant_id,
                ClaimMergeRequest(claim_ids=data.claim_ids, reason="Concurrent exact merge."),
                "concurrent-merge-key",
                "reviewer-1",
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run_merge, range(2)))
    assert len({item.operation.id for item in results}) == 1
    assert sum(item.replayed for item in results) == 1
    with SessionLocal() as db:
        count = db.scalar(
            select(func.count(ClaimMergeOperation.id)).where(
                ClaimMergeOperation.tenant_id == data.tenant_id,
                ClaimMergeOperation.operation_kind == "merge",
                ClaimMergeOperation.status == "completed",
            )
        )
    assert count == 1


def test_current_and_historical_retrieval_preserve_canonical_evidence(exact_duplicate_pair):
    data = exact_duplicate_pair
    query = MemoryQueryRequest(
        query="Where does the subject work?",
        entity_name="Merge Subject",
        entity_type="person",
        predicate="works at",
        as_of_valid_time=datetime(2024, 6, 1, tzinfo=UTC),
    )
    with SessionLocal() as db:
        initial_revision = db.scalar(
            select(ClaimVersion.system_revision_from).where(
                ClaimVersion.tenant_id == data.tenant_id,
                ClaimVersion.claim_id == data.claim_ids[0],
                ClaimVersion.version_no == 1,
            )
        )
        before = retrieve_memories(db, data.tenant_id, query)
    assert len(before.claims) == 2
    assert {item.evidence_id for item in before.evidence} == set(data.evidence_ids)

    merge_result = merge(data, key="history-merge")
    canonical_id = merge_result.operation.canonical_claim_id
    with SessionLocal() as db:
        current = retrieve_memories(db, data.tenant_id, query)
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection,
        SessionLocal(bind=connection, expire_on_commit=False) as db,
        db.begin(),
    ):
        before_merge = retrieve_historical_memories(
            db,
            data.tenant_id,
            query.model_copy(update={"known_as_of_revision": initial_revision}),
        )
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as connection,
        SessionLocal(bind=connection, expire_on_commit=False) as db,
        db.begin(),
    ):
        after_merge = retrieve_historical_memories(
            db,
            data.tenant_id,
            query.model_copy(
                update={"known_as_of_revision": merge_result.operation.tenant_revision}
            ),
        )
    assert [item.claim_id for item in current.claims] == [canonical_id]
    assert {item.evidence_id for item in current.evidence} == set(data.evidence_ids)
    assert all(
        item.canonical_claim_id == canonical_id or item.claim_id == canonical_id
        for item in current.evidence
    )
    assert len(before_merge.claims) == 2
    assert {item.evidence_id for item in before_merge.evidence} == set(data.evidence_ids)
    assert [item.claim_id for item in after_merge.claims] == [canonical_id]
    assert {item.evidence_id for item in after_merge.evidence} == set(data.evidence_ids)
    assert all(
        item.canonical_claim_id == canonical_id or item.claim_id == canonical_id
        for item in after_merge.evidence
    )
    assert after_merge.completeness.is_complete


def test_reversal_restores_independent_retrieval(exact_duplicate_pair):
    data = exact_duplicate_pair
    merge_result = merge(data, key="reversal-retrieval")
    with SessionLocal() as db:
        merged = retrieve_memories(
            db,
            data.tenant_id,
            MemoryQueryRequest(
                query="Where does the subject work?",
                entity_name="Merge Subject",
                entity_type="person",
                predicate="works at",
                as_of_valid_time=datetime(2024, 6, 1, tzinfo=UTC),
            ),
        )
    with SessionLocal() as db, db.begin():
        reverse_claim_merge(
            db,
            data.tenant_id,
            merge_result.operation.id,
            "reversal-retrieval-key",
            "Restore independent assertions.",
            "reviewer-1",
        )
    with SessionLocal() as db:
        restored = retrieve_memories(
            db,
            data.tenant_id,
            MemoryQueryRequest(
                query="Where does the subject work?",
                entity_name="Merge Subject",
                entity_type="person",
                predicate="works at",
                as_of_valid_time=datetime(2024, 6, 1, tzinfo=UTC),
            ),
        )
    assert len(merged.claims) == 1
    assert len(restored.claims) == 2
    assert {item.evidence_id for item in restored.evidence} == set(data.evidence_ids)
    assert all(item.canonical_claim_id is None for item in restored.evidence)
