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
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import ClaimVersion, ConflictCaseVersion
from app.models.tenant import Tenant
from app.schemas.conflicts import ConflictDecisionRequest
from app.schemas.memory import MemoryQueryRequest
from app.services.conflict_resolution_service import (
    ConflictHistoryUnavailable,
    ConflictNotFound,
    IdempotencyConflict,
    InvalidConflictSelection,
    InvalidConflictTransition,
    StaleConflictVersion,
    materialize_audit_pair,
    record_conflict_decision,
)
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_retrieval_service import retrieve_memories
from app.services.tenant_history import allocate_tenant_revision
from app.services.versioning_service import (
    stage_claim_version,
    stage_conflict_case_version,
)
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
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


@pytest.fixture
def conflict_data():
    tenant_a_id = uuid.uuid4()
    tenant_b_id = uuid.uuid4()
    slug_a = f"conflict-lifecycle-a-{tenant_a_id.hex}"
    slug_b = f"conflict-lifecycle-b-{tenant_b_id.hex}"
    ids = SimpleNamespace(tenant_a=tenant_a_id, tenant_b=tenant_b_id)
    start_a = datetime(2024, 1, 1, tzinfo=UTC)
    boundary = datetime(2024, 2, 1, tzinfo=UTC)
    end_b = datetime(2024, 3, 1, tzinfo=UTC)

    with SessionLocal.begin() as db:
        db.add_all(
            [
                Tenant(id=tenant_a_id, name="Conflict Lifecycle A", slug=slug_a),
                Tenant(id=tenant_b_id, name="Conflict Lifecycle B", slug=slug_b),
            ]
        )
        db.flush()
        subject_a = Entity(
            tenant_id=tenant_a_id,
            name="Morgan",
            normalized_name="morgan",
            entity_type="person",
            metadata_json={},
        )
        subject_b = Entity(
            tenant_id=tenant_b_id,
            name="Morgan",
            normalized_name="morgan",
            entity_type="person",
            metadata_json={},
        )
        db.add_all([subject_a, subject_b])
        db.flush()
        episode_a = Episode(
            tenant_id=tenant_a_id,
            source="test",
            content="Morgan works at Acme.",
            occurred_at=None,
            metadata_json={},
        )
        episode_b = Episode(
            tenant_id=tenant_a_id,
            source="test",
            content="Morgan works at Globex.",
            occurred_at=None,
            metadata_json={},
        )
        db.add_all([episode_a, episode_b])
        db.flush()
        old_claim = Claim(
            tenant_id=tenant_a_id,
            subject_entity_id=subject_a.id,
            predicate="works_at",
            object_value="Acme",
            object_data=None,
            status="disputed",
            confidence=0.8,
            valid_from=start_a,
            valid_to=boundary,
            scope={},
            scope_normalization_version="scope-v1",
        )
        new_claim = Claim(
            tenant_id=tenant_a_id,
            subject_entity_id=subject_a.id,
            predicate="works_at",
            object_value="Globex",
            object_data=None,
            status="disputed",
            confidence=0.7,
            valid_from=boundary,
            valid_to=end_b,
            scope={},
            scope_normalization_version="scope-v1",
        )
        foreign_claim = Claim(
            tenant_id=tenant_b_id,
            subject_entity_id=subject_b.id,
            predicate="works_at",
            object_value="OtherCo",
            object_data=None,
            status="pending",
            confidence=0.5,
            valid_from=start_a,
            valid_to=end_b,
            scope={},
            scope_normalization_version="scope-v1",
        )
        db.add_all([old_claim, new_claim, foreign_claim])
        db.flush()
        unassociated_claim = Claim(
            tenant_id=tenant_a_id,
            subject_entity_id=subject_a.id,
            predicate="lives_in",
            object_value="Paris",
            status="pending",
            confidence=0.5,
        )
        db.add(unassociated_claim)
        foreign_episode = Episode(
            tenant_id=tenant_b_id,
            source="test",
            content="Morgan works at OtherCo.",
            occurred_at=None,
            metadata_json={},
        )
        db.add(foreign_episode)
        db.flush()
        foreign_evidence = Evidence(
            tenant_id=tenant_b_id,
            claim_id=foreign_claim.id,
            episode_id=foreign_episode.id,
            evidence_type="supporting",
            quote="Morgan works at OtherCo.",
            confidence=0.9,
            extraction_metadata={},
        )
        db.add(foreign_evidence)
        db.flush()
        foreign_alternative = Claim(
            tenant_id=tenant_b_id,
            subject_entity_id=subject_b.id,
            predicate="works_at",
            object_value="OtherCorp",
            object_data=None,
            status="disputed",
            confidence=0.4,
            valid_from=start_a,
            valid_to=end_b,
        )
        db.add(foreign_alternative)
        db.flush()
        db.add_all(
            [
                Evidence(
                    tenant_id=tenant_a_id,
                    claim_id=old_claim.id,
                    episode_id=episode_a.id,
                    evidence_type="supporting",
                    quote="Morgan works at Acme.",
                    confidence=0.9,
                    extraction_metadata={},
                ),
                Evidence(
                    tenant_id=tenant_a_id,
                    claim_id=new_claim.id,
                    episode_id=episode_b.id,
                    evidence_type="supporting",
                    quote="Morgan works at Globex.",
                    confidence=0.9,
                    extraction_metadata={},
                ),
            ]
        )
        case = ConflictCase(
            tenant_id=tenant_a_id,
            conflict_type="value_mismatch",
            description="Different employers are recorded.",
            status="open",
            severity="high",
            details={"claim_ids": [str(old_claim.id), str(new_claim.id)]},
        )
        db.add(case)
        db.flush()
        db.execute(
            conflict_case_claims.insert(),
            [
                {"tenant_id": tenant_a_id, "conflict_case_id": case.id, "claim_id": old_claim.id},
                {"tenant_id": tenant_a_id, "conflict_case_id": case.id, "claim_id": new_claim.id},
            ],
        )
        stage_conflict_case_version(db, case)
        foreign_case = ConflictCase(
            tenant_id=tenant_b_id,
            conflict_type="value_mismatch",
            description="Foreign tenant conflict.",
            status="open",
            severity="medium",
            details={"claim_ids": [str(foreign_claim.id), str(foreign_alternative.id)]},
        )
        db.add(foreign_case)
        db.flush()
        db.execute(
            conflict_case_claims.insert(),
            [
                {"tenant_id": tenant_b_id, "conflict_case_id": foreign_case.id, "claim_id": foreign_claim.id},
                {"tenant_id": tenant_b_id, "conflict_case_id": foreign_case.id, "claim_id": foreign_alternative.id},
            ],
        )
        ids.case_id = case.id
        ids.old_claim_id = old_claim.id
        ids.new_claim_id = new_claim.id
        ids.foreign_claim_id = foreign_claim.id
        ids.foreign_case_id = foreign_case.id
        ids.unassociated_claim_id = unassociated_claim.id
        ids.foreign_evidence_id = foreign_evidence.id
        ids.episode_a_id = episode_a.id
        ids.episode_b_id = episode_b.id
        ids.audit_pair_ids = None
        ids.audit_event_id = None

    yield ids


def make_decision(
    kind,
    selected_id=None,
    rationale="Reviewed source evidence.",
    evidence_ids=(),
    expected_case_version_no=1,
):
    return ConflictDecisionRequest(
        expected_case_version_no=expected_case_version_no,
        decision_type=kind,
        selected_claim_id=selected_id,
        rationale=rationale,
        supporting_evidence_ids=list(evidence_ids),
    )


def record(data, payload, key="request-1"):
    with SessionLocal() as db, db.begin():
        return record_conflict_decision(
            db, data.tenant_a, data.case_id, payload, key
        )


@pytest.mark.parametrize(
    "kind,selected,status,selected_status",
    [
        ("accept", "old", "resolved", "accepted"),
        ("reject", "old", "open", "rejected"),
        ("defer", None, "under_review", "disputed"),
        ("dismiss", None, "dismissed", "disputed"),
    ],
)
def test_decision_types_apply_approved_status_transitions(
    conflict_data, kind, selected, status, selected_status
):
    selected_id = (
        conflict_data.old_claim_id
        if selected == "old"
        else conflict_data.new_claim_id
        if selected == "new"
        else None
    )
    result = record(conflict_data, make_decision(kind, selected_id))

    assert result.conflict.status == status
    with SessionLocal() as db:
        claims = {
            claim.id: claim.status
            for claim in db.scalars(
                select(Claim).where(Claim.tenant_id == conflict_data.tenant_a)
            ).all()
        }
        events = db.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == conflict_data.tenant_a,
                AuditEvent.action == "conflict_decision_recorded",
            )
        ).all()
    assert claims[conflict_data.old_claim_id] == selected_status
    assert claims[conflict_data.new_claim_id] == "disputed"
    assert len(events) == 1
    assert events[0].event_metadata["decision_id"] == str(result.decision.id)
    assert result.decision.decided_by == "demo-reviewer (unauthenticated)"
    with SessionLocal() as db:
        versions = db.scalars(
            select(ConflictCaseVersion)
            .where(
                ConflictCaseVersion.tenant_id == conflict_data.tenant_a,
                ConflictCaseVersion.conflict_case_id == conflict_data.case_id,
            )
            .order_by(ConflictCaseVersion.version_no)
        ).all()
    assert [version.version_no for version in versions] == [1, 2]


@pytest.mark.parametrize(
    "kind,selected",
    [("accept", None), ("reject", None), ("supersede", None), ("defer", uuid.uuid4()), ("dismiss", uuid.uuid4())],
)
def test_schema_enforces_selection_requirements(kind, selected):
    with pytest.raises(ValueError):
        make_decision(kind, selected)


def test_selected_claim_must_be_associated_with_conflict(conflict_data):
    with pytest.raises(InvalidConflictSelection):
        record(
            conflict_data,
            make_decision("accept", conflict_data.foreign_claim_id),
        )


def test_database_rejects_same_tenant_claim_not_associated_with_case(conflict_data):
    db = SessionLocal()
    try:
        db.add(
            MemoryDecision(
                tenant_id=conflict_data.tenant_a,
                conflict_case_id=conflict_data.case_id,
                selected_claim_id=conflict_data.unassociated_claim_id,
                decision_type="accept",
                idempotency_key="invalid-association",
                rationale="Should violate the case membership foreign key.",
                decision_method="manual_demo_review",
                decided_by="test",
                decision_metadata={},
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.rollback()
        db.close()


def test_database_enforces_idempotency_key_unique_per_conflict(conflict_data):
    db = SessionLocal()
    try:
        db.add_all(
            [
                MemoryDecision(
                    tenant_id=conflict_data.tenant_a,
                    conflict_case_id=conflict_data.case_id,
                    selected_claim_id=None,
                    decision_type="defer",
                    idempotency_key="duplicate-database-key",
                    rationale="Defer review.",
                    decision_method="manual_demo_review",
                    decided_by="test",
                    decision_metadata={},
                ),
                MemoryDecision(
                    tenant_id=conflict_data.tenant_a,
                    conflict_case_id=conflict_data.case_id,
                    selected_claim_id=None,
                    decision_type="defer",
                    idempotency_key="duplicate-database-key",
                    rationale="Defer review again.",
                    decision_method="manual_demo_review",
                    decided_by="test",
                    decision_metadata={},
                ),
            ]
        )
        with pytest.raises(IntegrityError):
            db.commit()
    finally:
        db.rollback()
        db.close()


def test_cross_tenant_conflict_is_not_found(conflict_data):
    with SessionLocal() as db, db.begin(), pytest.raises(ConflictNotFound):
        record_conflict_decision(
            db,
            conflict_data.tenant_b,
            conflict_data.case_id,
            make_decision("accept", conflict_data.old_claim_id),
            "cross-tenant",
        )


def test_supporting_evidence_must_belong_to_case(conflict_data):
    with pytest.raises(InvalidConflictSelection):
        record(
            conflict_data,
            make_decision(
                "accept",
                conflict_data.old_claim_id,
                evidence_ids=[uuid.uuid4()],
            ),
        )


def test_cross_tenant_evidence_is_rejected(conflict_data):
    with pytest.raises(InvalidConflictSelection):
        record(
            conflict_data,
            make_decision(
                "accept",
                conflict_data.old_claim_id,
                evidence_ids=[conflict_data.foreign_evidence_id],
            ),
        )


def test_accept_preserves_claims_evidence_and_validity_intervals(conflict_data):
    record(conflict_data, make_decision("accept", conflict_data.new_claim_id))
    with SessionLocal() as db:
        old = db.get(Claim, conflict_data.old_claim_id)
        selected = db.get(Claim, conflict_data.new_claim_id)
        evidence_count = db.scalar(
            select(func.count(Evidence.id)).where(
                Evidence.tenant_id == conflict_data.tenant_a,
                Evidence.claim_id.in_([old.id, selected.id]),
            )
        )
    assert old.valid_from == datetime(2024, 1, 1, tzinfo=UTC)
    assert old.valid_to == datetime(2024, 2, 1, tzinfo=UTC)
    assert selected.valid_from == datetime(2024, 2, 1, tzinfo=UTC)
    assert selected.valid_to == datetime(2024, 3, 1, tzinfo=UTC)
    assert evidence_count == 2


def test_valid_decision_can_follow_rejection_while_case_remains_open(conflict_data):
    rejected = record(
        conflict_data,
        make_decision("reject", conflict_data.old_claim_id),
        key="reject-first",
    )
    assert rejected.conflict.status == "open"

    accepted = record(
        conflict_data,
        make_decision(
            "accept", conflict_data.new_claim_id, expected_case_version_no=2
        ),
        key="accept-after-reject",
    )
    assert accepted.conflict.status == "resolved"
    with SessionLocal() as db:
        old = db.scalar(
            select(Claim).where(
                Claim.tenant_id == conflict_data.tenant_a,
                Claim.id == conflict_data.old_claim_id,
            )
        )
        new = db.scalar(
            select(Claim).where(
                Claim.tenant_id == conflict_data.tenant_a,
                Claim.id == conflict_data.new_claim_id,
            )
        )
        decision_count = db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == conflict_data.case_id,
            )
        )
    assert old.status == "rejected"
    assert new.status == "accepted"
    assert decision_count == 2


def test_supersede_requires_and_applies_adjacent_fully_known_intervals(conflict_data):
    result = record(
        conflict_data,
        make_decision("supersede", conflict_data.new_claim_id),
    )
    with SessionLocal() as db:
        old = db.get(Claim, conflict_data.old_claim_id)
        replacement = db.get(Claim, conflict_data.new_claim_id)
    assert result.conflict.status == "resolved"
    assert old.status == "superseded"
    assert replacement.status == "accepted"
    assert old.valid_to == replacement.valid_from
    assert result.decision.decision_metadata["superseded_claim_ids"] == [str(old.id)]


def test_restricted_runtime_supersede_closes_existing_claim_and_case_versions(
    conflict_data,
):
    with SessionLocal.begin() as db:
        allocate_tenant_revision(db, conflict_data.tenant_a, "versioned_conflict_seed")
        old = db.get(Claim, conflict_data.old_claim_id)
        new = db.get(Claim, conflict_data.new_claim_id)
        case = db.get(ConflictCase, conflict_data.case_id)
        stage_claim_version(db, old)
        stage_claim_version(db, new)
        stage_conflict_case_version(db, case)

    with versioned_runtime_session() as db:
        assert db.scalar(text("SELECT current_user")) == "memorymesh_versioned_runtime"
        result = record_conflict_decision(
            db,
            conflict_data.tenant_a,
            conflict_data.case_id,
            make_decision(
                "supersede",
                conflict_data.new_claim_id,
                expected_case_version_no=2,
            ),
            "runtime-supersede",
        )
        db.commit()
        assert result.decision.decision_type == "supersede"

    with SessionLocal() as db:
        old_versions = db.scalars(
            select(ClaimVersion)
            .where(
                ClaimVersion.tenant_id == conflict_data.tenant_a,
                ClaimVersion.claim_id == conflict_data.old_claim_id,
            )
            .order_by(ClaimVersion.system_revision_from)
        ).all()
        case_versions = db.scalars(
            select(ConflictCaseVersion)
            .where(
                ConflictCaseVersion.tenant_id == conflict_data.tenant_a,
                ConflictCaseVersion.conflict_case_id == conflict_data.case_id,
            )
            .order_by(ConflictCaseVersion.system_revision_from)
        ).all()
        old = db.get(Claim, conflict_data.old_claim_id)
    assert old.status == "superseded"
    assert len(old_versions) == 2
    assert old_versions[0].system_revision_to == old_versions[1].system_revision_from
    assert old_versions[1].status == "superseded"
    assert len(case_versions) == 3
    assert case_versions[0].system_revision_to == case_versions[1].system_revision_from
    assert case_versions[1].system_revision_to == case_versions[2].system_revision_from
    assert case_versions[2].status == "resolved"
    assert case_versions[2].version_no == 3


def test_retrieval_honors_accept_and_old_reconciliation_audit(conflict_data):
    with SessionLocal.begin() as db:
        event = AuditEvent(
            tenant_id=conflict_data.tenant_a,
            action="claim_pair_reconciled",
            resource_type="claim_pair",
            resource_id=min(conflict_data.old_claim_id, conflict_data.new_claim_id),
            event_metadata={
                "outcome": "conflict",
                "claim_ids": [
                    str(value)
                    for value in sorted(
                        [conflict_data.old_claim_id, conflict_data.new_claim_id]
                    )
                ],
                "evidence_ids": [],
            },
        )
        db.add(event)
    record(conflict_data, make_decision("accept", conflict_data.new_claim_id))
    as_of = datetime(2024, 2, 15, tzinfo=UTC)
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            conflict_data.tenant_a,
            MemoryQueryRequest(
                query="Morgan employer",
                entity_name="Morgan",
                predicate="works_at",
                as_of_valid_time=as_of,
            ),
        )
    response = decide_memory_answer(
        MemoryQueryRequest(
            query="Morgan employer",
            entity_name="Morgan",
            predicate="works_at",
            as_of_valid_time=as_of,
        ),
        result,
        as_of,
    )
    assert response.status == "QUALIFIED_ANSWER"
    assert str(conflict_data.new_claim_id) in response.answer
    assert "Globex" in response.answer
    assert "Acme" not in response.answer


def test_retrieval_keeps_superseded_claim_for_historical_valid_time(conflict_data):
    record(
        conflict_data,
        make_decision("supersede", conflict_data.new_claim_id),
    )
    as_of = datetime(2024, 1, 15, tzinfo=UTC)
    request = MemoryQueryRequest(
        query="Morgan employer",
        entity_name="Morgan",
        predicate="works_at",
        as_of_valid_time=as_of,
    )
    with SessionLocal() as db:
        result = retrieve_memories(db, conflict_data.tenant_a, request)
    response = decide_memory_answer(request, result, as_of)
    assert response.status == "ANSWER"
    assert "historical stored memory" in response.answer
    assert "Acme" in response.answer


@pytest.mark.parametrize("interval_case", ["overlap", "unknown"])
def test_supersede_rejects_overlapping_or_incomplete_intervals(conflict_data, interval_case):
    with SessionLocal.begin() as db:
        replacement = db.get(Claim, conflict_data.new_claim_id)
        if interval_case == "overlap":
            replacement.valid_from = datetime(2024, 1, 15, tzinfo=UTC)
        else:
            replacement.valid_from = None
    with pytest.raises(InvalidConflictTransition):
        record(
            conflict_data,
            make_decision("supersede", conflict_data.new_claim_id),
            key=f"bad-{interval_case}",
        )


def test_terminal_conflict_cannot_be_replaced(conflict_data):
    record(conflict_data, make_decision("accept", conflict_data.old_claim_id))
    with pytest.raises(InvalidConflictTransition):
        record(
            conflict_data,
            make_decision("reject", conflict_data.new_claim_id),
            key="second-terminal",
        )


def test_idempotent_retry_returns_existing_decision_and_conflict_returns_409(conflict_data):
    payload = make_decision("accept", conflict_data.old_claim_id)
    first = record(conflict_data, payload, "same-key")
    repeated = record(conflict_data, payload, "same-key")
    assert repeated.replayed is True
    assert repeated.decision.id == first.decision.id
    with pytest.raises(IdempotencyConflict):
        record(
            conflict_data,
            make_decision("accept", conflict_data.new_claim_id),
            "same-key",
        )
    with SessionLocal() as db:
        assert db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == conflict_data.case_id,
            )
        ) == 1
        assert db.scalar(
            select(func.count(ConflictCaseVersion.id)).where(
                ConflictCaseVersion.tenant_id == conflict_data.tenant_a,
                ConflictCaseVersion.conflict_case_id == conflict_data.case_id,
            )
        ) == 2


def test_legacy_idempotency_replay_accepts_new_version_field(conflict_data):
    from app.services.conflict_resolution_service import _same_request

    legacy_decision = MemoryDecision(
        tenant_id=conflict_data.tenant_a,
        conflict_case_id=conflict_data.case_id,
        selected_claim_id=conflict_data.old_claim_id,
        decision_type="accept",
        idempotency_key="legacy-key",
        rationale="Reviewed source evidence.",
        decision_method="manual_review",
        decided_by="reviewer-test",
        decision_metadata={"supporting_evidence_ids": []},
    )
    current_payload = make_decision(
        "accept",
        conflict_data.old_claim_id,
        expected_case_version_no=2,
    )
    assert _same_request(legacy_decision, current_payload)


@pytest.mark.parametrize("first_decision", ["defer", "reject"])
def test_stale_case_version_after_nonterminal_decision_is_rejected(
    conflict_data, first_decision
):
    selected = conflict_data.old_claim_id if first_decision == "reject" else None
    record(conflict_data, make_decision(first_decision, selected), "first-review")

    with pytest.raises(StaleConflictVersion):
        record(
            conflict_data,
            make_decision(
                "accept",
                conflict_data.new_claim_id,
                expected_case_version_no=1,
            ),
            "stale-review",
        )

    with SessionLocal() as db:
        current = db.scalar(
            select(ConflictCaseVersion.version_no).where(
                ConflictCaseVersion.tenant_id == conflict_data.tenant_a,
                ConflictCaseVersion.conflict_case_id == conflict_data.case_id,
                ConflictCaseVersion.system_revision_to.is_(None),
            )
        )
        decisions = db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == conflict_data.case_id,
            )
        )
    assert current == 2
    assert decisions == 1


def test_missing_current_case_version_fails_closed(conflict_data):
    unversioned_case_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        case = ConflictCase(
            id=unversioned_case_id,
            tenant_id=conflict_data.tenant_a,
            conflict_type="value_mismatch",
            description="Unversioned fixture case.",
            status="open",
            severity="medium",
            details={},
        )
        db.add(case)
        db.flush()
        db.execute(
            conflict_case_claims.insert(),
            [
                {
                    "tenant_id": conflict_data.tenant_a,
                    "conflict_case_id": unversioned_case_id,
                    "claim_id": claim_id,
                }
                for claim_id in (conflict_data.old_claim_id, conflict_data.new_claim_id)
            ],
        )

    with pytest.raises(ConflictHistoryUnavailable), SessionLocal.begin() as db:
        record_conflict_decision(
            db,
            conflict_data.tenant_a,
            unversioned_case_id,
            make_decision("defer"),
            "unversioned-case",
        )
    with SessionLocal() as db:
        assert db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == unversioned_case_id,
            )
        ) == 0


def test_concurrent_terminal_decisions_serialize_on_conflict_row(conflict_data):
    barrier = Barrier(2)

    def worker(claim_id):
        with SessionLocal() as db, db.begin():
            barrier.wait(timeout=10)
            try:
                return record_conflict_decision(
                    db,
                    conflict_data.tenant_a,
                    conflict_data.case_id,
                    make_decision("accept", claim_id),
                    str(uuid.uuid4()),
                )
            except InvalidConflictTransition:
                return "stale-conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(worker, [conflict_data.old_claim_id, conflict_data.new_claim_id])
        )
    assert sum(result == "stale-conflict" for result in results) == 1
    assert sum(not isinstance(result, str) for result in results) == 1
    with SessionLocal() as db:
        assert db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == conflict_data.case_id,
            )
        ) == 1
        assert db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == conflict_data.tenant_a,
                AuditEvent.action == "conflict_decision_recorded",
            )
        ) == 1


def test_explicit_rollback_reverts_decision_status_and_audit(conflict_data):
    db = SessionLocal()
    try:
        db.begin()
        record_conflict_decision(
            db,
            conflict_data.tenant_a,
            conflict_data.case_id,
            make_decision("accept", conflict_data.old_claim_id),
            "will-rollback",
        )
        db.rollback()
    finally:
        db.close()
    with SessionLocal() as db:
        assert db.scalar(
            select(ConflictCase.status).where(ConflictCase.id == conflict_data.case_id)
        ) == "open"
        assert db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.conflict_case_id == conflict_data.case_id
            )
        ) == 0


def test_version_persistence_failure_rolls_back_decision_audit_and_projection(
    conflict_data, monkeypatch
):
    from app.services import versioning_service

    def fail_claim_version_persistence(*args, **kwargs):
        raise RuntimeError("simulated immutable version persistence failure")

    monkeypatch.setattr(
        versioning_service,
        "_write_claim_versions",
        fail_claim_version_persistence,
    )

    with pytest.raises(
        RuntimeError, match="simulated immutable version persistence failure"
    ), SessionLocal.begin() as db:
        record_conflict_decision(
            db,
            conflict_data.tenant_a,
            conflict_data.case_id,
            make_decision("accept", conflict_data.old_claim_id),
            "version-write-failure",
        )

    with SessionLocal() as db:
        case = db.scalar(
            select(ConflictCase).where(
                ConflictCase.tenant_id == conflict_data.tenant_a,
                ConflictCase.id == conflict_data.case_id,
            )
        )
        claim = db.scalar(
            select(Claim).where(
                Claim.tenant_id == conflict_data.tenant_a,
                Claim.id == conflict_data.old_claim_id,
            )
        )
        decision_count = db.scalar(
            select(func.count(MemoryDecision.id)).where(
                MemoryDecision.tenant_id == conflict_data.tenant_a,
                MemoryDecision.conflict_case_id == conflict_data.case_id,
            )
        )
        audit_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == conflict_data.tenant_a,
                AuditEvent.action == "conflict_decision_recorded",
                AuditEvent.resource_id == conflict_data.case_id,
            )
        )
        case_version_count = db.scalar(
            select(func.count(ConflictCaseVersion.id)).where(
                ConflictCaseVersion.tenant_id == conflict_data.tenant_a,
                ConflictCaseVersion.conflict_case_id == conflict_data.case_id,
            )
        )
    assert case.status == "open"
    assert claim.status == "disputed"
    assert decision_count == 0
    assert audit_count == 0
    assert case_version_count == 1


def test_audit_only_pair_materializes_once_and_can_be_resolved(conflict_data):
    with SessionLocal.begin() as db:
        subject = db.get(Claim, conflict_data.old_claim_id).subject_entity_id
        first = Claim(
            tenant_id=conflict_data.tenant_a,
            subject_entity_id=subject,
            predicate="department",
            object_value="Finance",
            status="pending",
            confidence=0.5,
        )
        second = Claim(
            tenant_id=conflict_data.tenant_a,
            subject_entity_id=subject,
            predicate="department",
            object_value="Research",
            status="pending",
            confidence=0.5,
        )
        db.add_all([first, second])
        db.flush()
        ids = sorted([first.id, second.id])
        event = AuditEvent(
            tenant_id=conflict_data.tenant_a,
            action="claim_pair_reconciled",
            resource_type="claim_pair",
            resource_id=ids[0],
            description="Validity is unknown.",
            event_metadata={
                "outcome": "unresolved",
                "claim_ids": [str(value) for value in ids],
                "evidence_ids": [],
            },
        )
        db.add(event)
        db.flush()
        audit_id, selected_id = event.id, first.id
    tenant = Tenant(
        id=conflict_data.tenant_a,
        name="Conflict Lifecycle A",
        slug=f"conflict-lifecycle-a-{conflict_data.tenant_a.hex}",
    )
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        with TestClient(app) as client:
            api_result = client.post(f"/api/v1/conflicts/from-audit/{audit_id}")
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
    first_conflict_id = uuid.UUID(api_result.json()["conflict_id"])
    with SessionLocal() as db, db.begin():
        repeated = materialize_audit_pair(db, conflict_data.tenant_a, audit_id)
    assert api_result.status_code == 200
    assert api_result.json()["created"] is True
    assert repeated.created is False
    assert repeated.conflict_id == first_conflict_id
    with SessionLocal() as db:
        source_event_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.id == audit_id,
                AuditEvent.tenant_id == conflict_data.tenant_a,
            )
        )
        associated_ids = set(
            db.scalars(
                select(conflict_case_claims.c.claim_id).where(
                    conflict_case_claims.c.tenant_id == conflict_data.tenant_a,
                    conflict_case_claims.c.conflict_case_id == first_conflict_id,
                )
            ).all()
        )
    assert source_event_count == 1
    assert associated_ids == set(ids)
    with SessionLocal() as db, db.begin():
        result = record_conflict_decision(
            db,
            conflict_data.tenant_a,
            first_conflict_id,
            make_decision("accept", selected_id),
            "materialized-resolution",
        )
    assert result.conflict.status == "resolved"


def test_conflict_api_lists_details_resolves_and_hides_other_tenant(conflict_data):
    tenant = Tenant(
        id=conflict_data.tenant_a,
        name="Conflict Lifecycle A",
        slug=f"conflict-lifecycle-a-{conflict_data.tenant_a.hex}",
    )
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        with TestClient(app) as client:
            listing = client.get("/api/v1/conflicts")
            details = client.get(f"/api/v1/conflicts/{conflict_data.case_id}")
            resolved = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-accept"},
                json={
                    "expected_case_version_no": 1,
                    "decision_type": "accept",
                    "selected_claim_id": str(conflict_data.old_claim_id),
                    "rationale": "Reviewer checked the source.",
                    "supporting_evidence_ids": [],
                },
            )
            replayed = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-accept"},
                json={
                    "expected_case_version_no": 1,
                    "decision_type": "accept",
                    "selected_claim_id": str(conflict_data.old_claim_id),
                    "rationale": "Reviewer checked the source.",
                    "supporting_evidence_ids": [],
                },
            )
            conflicting_retry = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-accept"},
                json={
                    "expected_case_version_no": 1,
                    "decision_type": "accept",
                    "selected_claim_id": str(conflict_data.new_claim_id),
                    "rationale": "Different selection.",
                    "supporting_evidence_ids": [],
                },
            )
            invalid_transition = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-second-terminal"},
                json={
                    "expected_case_version_no": 1,
                    "decision_type": "accept",
                    "selected_claim_id": str(conflict_data.new_claim_id),
                    "rationale": "Try to replace decision.",
                    "supporting_evidence_ids": [],
                },
            )
            foreign = client.get(f"/api/v1/conflicts/{uuid.uuid4()}")
            cross_tenant = client.get(
                f"/api/v1/conflicts/{conflict_data.foreign_case_id}"
            )
            details_after = client.get(
                f"/api/v1/conflicts/{conflict_data.case_id}"
            )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)

    assert listing.status_code == 200
    assert listing.json()["total"] >= 1
    assert details.status_code == 200
    assert details.json()["case_version_no"] == 1
    assert len(details.json()["claims"]) == 2
    assert len(details.json()["evidence"]) == 2
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "resolved"
    assert resolved.json()["decision"]["decided_by"] == "demo-reviewer (unauthenticated)"
    assert replayed.status_code == 200
    assert replayed.json()["replayed"] is True
    assert conflicting_retry.status_code == 409
    assert invalid_transition.status_code == 409
    assert foreign.status_code == 404
    assert cross_tenant.status_code == 404
    assert len(details_after.json()["decisions"]) == 1
    assert details_after.json()["case_version_no"] == 2


def test_conflict_api_dismisses_without_changing_claims(conflict_data):
    tenant = Tenant(
        id=conflict_data.tenant_a,
        name="Conflict Lifecycle A",
        slug=f"conflict-lifecycle-a-{conflict_data.tenant_a.hex}",
    )
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        with TestClient(app) as client:
            response = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/dismiss",
                headers={"Idempotency-Key": "api-dismiss"},
                json={
                    "expected_case_version_no": 1,
                    "rationale": "Closed as an administrative review.",
                },
            )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
    with SessionLocal() as db:
        statuses = set(
            db.scalars(
                select(Claim.status).where(
                    Claim.tenant_id == conflict_data.tenant_a,
                    Claim.id.in_([conflict_data.old_claim_id, conflict_data.new_claim_id]),
                )
            ).all()
        )
    assert response.status_code == 200
    assert response.json()["status"] == "dismissed"
    assert statuses == {"disputed"}


def test_conflict_api_returns_409_for_stale_version_after_defer(conflict_data):
    tenant = Tenant(
        id=conflict_data.tenant_a,
        name="Conflict Lifecycle A",
        slug=f"conflict-lifecycle-a-{conflict_data.tenant_a.hex}",
    )
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        with TestClient(app) as client:
            current = client.get(f"/api/v1/conflicts/{conflict_data.case_id}")
            assert current.status_code == 200
            expected_version = current.json()["case_version_no"]
            deferred = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-defer-current"},
                json={
                    "expected_case_version_no": expected_version,
                    "decision_type": "defer",
                    "selected_claim_id": None,
                    "rationale": "Review needs more time.",
                    "supporting_evidence_ids": [],
                },
            )
            stale = client.post(
                f"/api/v1/conflicts/{conflict_data.case_id}/resolve",
                headers={"Idempotency-Key": "api-stale-accept"},
                json={
                    "expected_case_version_no": expected_version,
                    "decision_type": "accept",
                    "selected_claim_id": str(conflict_data.old_claim_id),
                    "rationale": "This was based on the earlier case view.",
                    "supporting_evidence_ids": [],
                },
            )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)

    assert deferred.status_code == 200
    assert stale.status_code == 409
    assert "changed since it was loaded" in stale.json()["detail"]
