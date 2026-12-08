import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier

import pytest
from app.db.session import SessionLocal
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.services.reconciliation_policy import ReconciliationOutcome
from app.services.reconciliation_service import reconcile_new_claims
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError


@pytest.fixture
def memory():
    tenant_id = uuid.uuid4()
    slug = f"reconcile-test-{tenant_id.hex}"
    with SessionLocal.begin() as db:
        db.add(Tenant(id=tenant_id, name="Reconciliation Test", slug=slug))
    tenant = Tenant(id=tenant_id, name="Reconciliation Test", slug=slug)
    yield tenant
    # Versioned rows remain immutable; the test runner disposes its database.


def add_episode(tenant_id, content="support text"):
    episode_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            Episode(
                id=episode_id,
                tenant_id=tenant_id,
                source="test",
                content=content,
                occurred_at=None,
                metadata_json={},
            )
        )
    return episode_id


def add_entity(tenant_id, name="Alice", entity_type="person"):
    entity_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        db.add(
            Entity(
                id=entity_id,
                tenant_id=tenant_id,
                name=name,
                normalized_name=name.casefold(),
                entity_type=entity_type,
                metadata_json={},
            )
        )
    return entity_id


def add_claim(
    tenant_id,
    subject_id,
    episode_id,
    *,
    object_value="Blue",
    object_entity_id=None,
    object_data=None,
    predicate="favorite_color",
    status="pending",
    valid_from=datetime(2026, 1, 1, tzinfo=UTC),
    valid_to=datetime(2026, 3, 1, tzinfo=UTC),
    scope=None,
    scope_unknown=False,
    quote="Alice likes blue",
    evidence_confidence=0.5,
):
    claim_id = uuid.uuid4()
    with SessionLocal.begin() as db:
        claim = Claim(
            id=claim_id,
            tenant_id=tenant_id,
            subject_entity_id=subject_id,
            predicate=predicate,
            object_entity_id=object_entity_id,
            object_value=object_value,
            object_data=object_data,
            status=status,
            confidence=0.5,
            valid_from=valid_from,
            valid_to=valid_to,
            scope=None if scope_unknown else (scope if scope is not None else {}),
            scope_normalization_version="scope-v1" if not scope_unknown else None,
        )
        db.add(claim)
        db.flush()
        db.add(
            Evidence(
                tenant_id=tenant_id,
                claim_id=claim_id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote=quote,
                confidence=evidence_confidence,
                extraction_metadata={},
            )
        )
    return claim_id


def reconcile(tenant_id, claim_id):
    with SessionLocal() as db, db.begin():
        claim = db.scalar(
            select(Claim).where(
                Claim.id == claim_id,
                Claim.tenant_id == tenant_id,
            )
        )
        return reconcile_new_claims(db, tenant_id, [claim])


def test_conflict_disputes_claims_and_records_case_evidence_and_audit(memory):
    episode_a = add_episode(memory.id, "Alice likes blue")
    episode_b = add_episode(memory.id, "Alice likes red")
    subject_id = add_entity(memory.id)
    old_id = add_claim(
        memory.id, subject_id, episode_a, object_value="Blue", status="accepted"
    )
    new_id = add_claim(memory.id, subject_id, episode_b, object_value="Red")

    result = reconcile(memory.id, new_id)
    assert len(result) == 1
    assert result[0].decision.outcome is ReconciliationOutcome.CONFLICT
    assert result[0].conflict_case_id is not None

    with SessionLocal() as db:
        claims = db.scalars(
            select(Claim).where(Claim.tenant_id == memory.id).order_by(Claim.id)
        ).all()
        case = db.get(ConflictCase, result[0].conflict_case_id)
        association_ids = set(
            db.scalars(
                select(conflict_case_claims.c.claim_id).where(
                    conflict_case_claims.c.tenant_id == memory.id,
                    conflict_case_claims.c.conflict_case_id == case.id,
                )
            ).all()
        )
        event = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == memory.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
        evidence_ids = set(
            db.scalars(
                select(Evidence.id).where(
                    Evidence.tenant_id == memory.id,
                    Evidence.claim_id.in_([old_id, new_id]),
                )
            ).all()
        )

    assert {claim.status for claim in claims} == {"disputed"}
    assert case.status == "open"
    assert association_ids == {old_id, new_id}
    assert set(event.event_metadata["evidence_ids"]) == {
        str(evidence_id) for evidence_id in evidence_ids
    }
    assert event.event_metadata["outcome"] == "conflict"
    assert event.event_metadata["temporal_comparison"] == "overlapping"
    assert len(evidence_ids) == 2


def test_overlapping_employment_values_are_a_factual_conflict(memory):
    first_episode = add_episode(memory.id, "Alice works at Northstar Labs.")
    second_episode = add_episode(memory.id, "Alice works at Contoso.")
    subject_id = add_entity(memory.id)
    first_id = add_claim(
        memory.id,
        subject_id,
        first_episode,
        predicate="works_at",
        object_value="Northstar Labs",
        quote="Alice works at Northstar Labs.",
    )
    second_id = add_claim(
        memory.id,
        subject_id,
        second_episode,
        predicate="works_at",
        object_value="Contoso",
        quote="Alice works at Contoso.",
    )

    outcome = reconcile(memory.id, second_id)[0]

    assert outcome.decision.outcome is ReconciliationOutcome.CONFLICT
    assert set(outcome.claim_ids) == {first_id, second_id}
    assert outcome.conflict_case_id is not None


def test_nonoverlapping_employment_values_are_sequential(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(
        memory.id,
        subject_id,
        episode,
        predicate="works_at",
        object_value="Northstar Labs",
        valid_from=datetime(2024, 1, 1, tzinfo=UTC),
        valid_to=datetime(2024, 6, 1, tzinfo=UTC),
    )
    second_id = add_claim(
        memory.id,
        subject_id,
        episode,
        predicate="works_at",
        object_value="Contoso",
        valid_from=datetime(2024, 6, 1, tzinfo=UTC),
        valid_to=datetime(2025, 1, 1, tzinfo=UTC),
    )

    outcome = reconcile(memory.id, second_id)[0]

    assert outcome.decision.outcome is ReconciliationOutcome.SEQUENTIAL_CHANGE
    assert outcome.conflict_case_id is None


def test_overlapping_location_values_are_a_factual_conflict(memory):
    first_episode = add_episode(memory.id, "Alice lives in London.")
    second_episode = add_episode(memory.id, "Alice lives in Paris.")
    subject_id = add_entity(memory.id)
    first_id = add_claim(
        memory.id,
        subject_id,
        first_episode,
        predicate="lives_in",
        object_value="London",
        quote="Alice lives in London.",
    )
    second_id = add_claim(
        memory.id,
        subject_id,
        second_episode,
        predicate="lives_in",
        object_value="Paris",
        quote="Alice lives in Paris.",
    )

    outcome = reconcile(memory.id, second_id)[0]

    assert outcome.decision.outcome is ReconciliationOutcome.CONFLICT
    assert set(outcome.claim_ids) == {first_id, second_id}
    assert outcome.conflict_case_id is not None


def test_different_evidence_confidence_does_not_choose_a_conflict_winner(memory):
    first_episode = add_episode(memory.id, "Alice's favorite color is blue.")
    second_episode = add_episode(memory.id, "Alice's favorite color is green.")
    subject_id = add_entity(memory.id)
    first_id = add_claim(
        memory.id,
        subject_id,
        first_episode,
        predicate="favorite_color",
        object_value="Blue",
        quote="Alice's favorite color is blue.",
        evidence_confidence=0.99,
    )
    second_id = add_claim(
        memory.id,
        subject_id,
        second_episode,
        predicate="favorite_color",
        object_value="Green",
        quote="Alice's favorite color is green.",
        evidence_confidence=0.4,
    )

    outcome = reconcile(memory.id, second_id)[0]
    with SessionLocal() as db:
        evidence_rows = db.scalars(
            select(Evidence).where(
                Evidence.tenant_id == memory.id,
                Evidence.claim_id.in_([first_id, second_id]),
            )
        ).all()

    assert outcome.decision.outcome is ReconciliationOutcome.CONFLICT
    assert outcome.conflict_case_id is not None
    assert {float(item.confidence) for item in evidence_rows} == {0.99, 0.4}


def test_postgres_rejects_empty_validity_interval(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    boundary = datetime(2026, 1, 1, tzinfo=UTC)
    with SessionLocal() as db:
        db.add(
            Claim(
                tenant_id=memory.id,
                subject_entity_id=subject_id,
                predicate="favorite_color",
                object_value="Blue",
                status="pending",
                confidence=0.5,
                valid_from=boundary,
                valid_to=boundary,
            )
        )
        with pytest.raises(IntegrityError):
            db.flush()
        db.rollback()
    assert episode is not None


def test_reconciliation_is_idempotent_for_an_already_audited_pair(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode, object_value="Blue")
    new_id = add_claim(memory.id, subject_id, episode, object_value="Red")

    assert reconcile(memory.id, new_id)
    assert reconcile(memory.id, new_id) == []
    with SessionLocal() as db:
        assert (
            db.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.tenant_id == memory.id,
                    AuditEvent.action == "claim_pair_reconciled",
                )
            )
            == 1
        )
        assert (
            db.scalar(
                select(func.count(ConflictCase.id)).where(
                    ConflictCase.tenant_id == memory.id
                )
            )
            == 1
        )


def test_equivalent_claims_are_audited_as_duplicates_without_conflict(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode, object_value="Light Blue")
    new_id = add_claim(memory.id, subject_id, episode, object_value=" light   blue ")

    result = reconcile(memory.id, new_id)
    with SessionLocal() as db:
        case_count = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == memory.id
            )
        )
        statuses = set(
            db.scalars(select(Claim.status).where(Claim.tenant_id == memory.id)).all()
        )
        event = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == memory.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
    assert result[0].decision.outcome is ReconciliationOutcome.DUPLICATE
    assert case_count == 0
    assert statuses == {"pending"}
    assert event.event_metadata["outcome"] == "duplicate"


def test_unknown_validity_is_audited_unresolved_without_status_change(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode, object_value="Blue", valid_to=None)
    new_id = add_claim(memory.id, subject_id, episode, object_value="Red")

    result = reconcile(memory.id, new_id)
    with SessionLocal() as db:
        statuses = set(
            db.scalars(select(Claim.status).where(Claim.tenant_id == memory.id)).all()
        )
        event = db.scalar(
            select(AuditEvent).where(
                AuditEvent.tenant_id == memory.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
        case_count = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == memory.id
            )
        )
        case = db.scalar(
            select(ConflictCase).where(ConflictCase.tenant_id == memory.id)
        )
    assert result[0].decision.outcome is ReconciliationOutcome.UNRESOLVED
    assert statuses == {"pending"}
    assert event.event_metadata["temporal_comparison"] == "unknown"
    assert case_count == 1
    assert result[0].conflict_case_id is not None
    assert case.conflict_type == "insufficient_temporal_evidence"


def test_sequential_values_remain_historical_and_not_disputed(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(
        memory.id,
        subject_id,
        episode,
        object_value="Blue",
        valid_from=datetime(2026, 1, 1, tzinfo=UTC),
        valid_to=datetime(2026, 2, 1, tzinfo=UTC),
    )
    new_id = add_claim(
        memory.id,
        subject_id,
        episode,
        object_value="Green",
        valid_from=datetime(2026, 2, 1, tzinfo=UTC),
        valid_to=datetime(2026, 4, 1, tzinfo=UTC),
    )

    result = reconcile(memory.id, new_id)
    with SessionLocal() as db:
        statuses = set(
            db.scalars(select(Claim.status).where(Claim.tenant_id == memory.id))
        )
        cases = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == memory.id
            )
        )

    assert result[0].decision.outcome is ReconciliationOutcome.SEQUENTIAL_CHANGE
    assert statuses == {"pending"}
    assert cases == 0


def test_rejected_claim_is_not_reactivated_or_audited(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode, object_value="Blue", status="rejected")
    new_id = add_claim(memory.id, subject_id, episode, object_value="Red")

    assert reconcile(memory.id, new_id) == []
    with SessionLocal() as db:
        statuses = list(
            db.scalars(select(Claim.status).where(Claim.tenant_id == memory.id))
        )
        events = db.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.tenant_id == memory.id)
        )
    assert sorted(statuses) == ["pending", "rejected"]
    assert events == 0


def test_superseded_claim_participates_but_is_not_marked_disputed(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    old_id = add_claim(
        memory.id, subject_id, episode, object_value="Blue", status="superseded"
    )
    new_id = add_claim(memory.id, subject_id, episode, object_value="Red")

    result = reconcile(memory.id, new_id)
    with SessionLocal() as db:
        statuses = {
            claim.id: claim.status
            for claim in db.scalars(
                select(Claim).where(Claim.tenant_id == memory.id)
            ).all()
        }
    assert result[0].decision.outcome is ReconciliationOutcome.CONFLICT
    assert statuses[old_id] == "superseded"
    assert statuses[new_id] == "disputed"


def test_concurrent_reconciliation_creates_one_case_and_audit(memory):
    episode = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode, object_value="Blue")
    new_id = add_claim(memory.id, subject_id, episode, object_value="Red")
    barrier = Barrier(2)

    def run():
        barrier.wait(timeout=10)
        return reconcile(memory.id, new_id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: run(), range(2)))

    with SessionLocal() as db:
        event_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == memory.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
        case_count = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == memory.id
            )
        )
        disputed_count = db.scalar(
            select(func.count(Claim.id)).where(
                Claim.tenant_id == memory.id,
                Claim.status == "disputed",
            )
        )
    assert event_count == 1
    assert case_count == 1
    assert disputed_count == 2


def test_concurrent_reconciliation_of_different_episode_claims_is_serialized(memory):
    episode_a = add_episode(memory.id, "Alice likes blue")
    episode_b = add_episode(memory.id, "Alice likes red")
    assert episode_a != episode_b
    subject_id = add_entity(memory.id)
    claim_a = add_claim(
        memory.id,
        subject_id,
        episode_a,
        object_value="Blue",
        predicate="favorite_color",
    )
    claim_b = add_claim(
        memory.id,
        subject_id,
        episode_b,
        object_value="Red",
        predicate="favorite color",
    )
    barrier = Barrier(2)

    def run(claim_id):
        with SessionLocal() as db, db.begin():
            new_claim = db.scalar(
                select(Claim).where(
                    Claim.id == claim_id,
                    Claim.tenant_id == memory.id,
                )
            )
            barrier.wait(timeout=10)
            return reconcile_new_claims(db, memory.id, [new_claim])

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run, claim_id) for claim_id in (claim_a, claim_b)]
        [future.result() for future in futures]

    with SessionLocal() as db:
        event_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == memory.id,
                AuditEvent.action == "claim_pair_reconciled",
            )
        )
        case = db.scalar(
            select(ConflictCase).where(ConflictCase.tenant_id == memory.id)
        )
        case_count = db.scalar(
            select(func.count(ConflictCase.id)).where(
                ConflictCase.tenant_id == memory.id,
                ConflictCase.status == "open",
            )
        )
        associated_claim_ids = list(
            db.scalars(
                select(conflict_case_claims.c.claim_id).where(
                    conflict_case_claims.c.tenant_id == memory.id,
                    conflict_case_claims.c.conflict_case_id == case.id,
                )
            ).all()
        )
        claim_statuses = {
            claim.id: claim.status
            for claim in db.scalars(
                select(Claim).where(Claim.tenant_id == memory.id)
            ).all()
        }
        evidence_count = db.scalar(
            select(func.count(Evidence.id)).where(
                Evidence.tenant_id == memory.id,
                Evidence.claim_id.in_([claim_a, claim_b]),
            )
        )

    assert event_count == 1
    assert case_count == 1
    assert set(associated_claim_ids) == {claim_a, claim_b}
    assert len(associated_claim_ids) == len(set(associated_claim_ids)) == 2
    assert claim_statuses == {claim_a: "disputed", claim_b: "disputed"}
    assert evidence_count == 2


def test_disjoint_explicit_scopes_coexist_without_conflict(memory):
    episode_id = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    first = add_claim(
        memory.id,
        subject_id,
        episode_id,
        object_value="3.12",
        scope={"environment": "production"},
    )
    second = add_claim(
        memory.id,
        subject_id,
        episode_id,
        object_value="3.11",
        scope={"environment": "staging"},
    )

    with SessionLocal.begin() as db:
        new_claim = db.scalar(
            select(Claim).where(Claim.tenant_id == memory.id, Claim.id == second)
        )
        result = reconcile_new_claims(db, memory.id, [new_claim])[0]

    assert result.decision.outcome is ReconciliationOutcome.COEXIST
    assert result.conflict_case_id is None
    with SessionLocal() as db:
        statuses = dict(
            db.execute(
                select(Claim.id, Claim.status).where(
                    Claim.tenant_id == memory.id, Claim.id.in_([first, second])
                )
            ).all()
        )
        assert db.scalar(
            select(func.count())
            .select_from(ConflictCase)
            .where(ConflictCase.tenant_id == memory.id)
        ) == 0
    assert statuses == {first: "pending", second: "pending"}


def test_supported_technology_values_in_one_source_passage_coexist(memory):
    quote = "The project uses Python, PostgreSQL and Apache Airflow."
    episode_id = add_episode(memory.id, quote)
    subject_id = add_entity(memory.id, "The project", "concept")
    first = add_claim(
        memory.id,
        subject_id,
        episode_id,
        predicate="uses",
        object_value="Python",
        valid_from=None,
        valid_to=None,
        scope_unknown=True,
        quote=quote,
    )
    second = add_claim(
        memory.id,
        subject_id,
        episode_id,
        predicate="uses",
        object_value="PostgreSQL",
        valid_from=None,
        valid_to=None,
        scope_unknown=True,
        quote=quote,
    )

    with SessionLocal.begin() as db:
        new_claim = db.scalar(
            select(Claim).where(Claim.tenant_id == memory.id, Claim.id == second)
        )
        result = reconcile_new_claims(db, memory.id, [new_claim])[0]

    assert result.claim_ids == tuple(sorted((first, second)))
    assert result.decision.outcome is ReconciliationOutcome.COEXIST
    assert "same supporting source passage" in result.decision.reason
    assert result.conflict_case_id is None
    with SessionLocal() as db:
        assert db.scalar(
            select(func.count()).select_from(ConflictCase).where(
                ConflictCase.tenant_id == memory.id
            )
        ) == 0


def test_unknown_scope_difference_is_reviewable_not_confirmed_conflict(memory):
    episode_id = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    first = add_claim(
        memory.id,
        subject_id,
        episode_id,
        object_value="3.12",
        scope_unknown=True,
    )
    second = add_claim(
        memory.id,
        subject_id,
        episode_id,
        object_value="3.11",
        scope={"environment": "production"},
    )

    with SessionLocal.begin() as db:
        new_claim = db.scalar(
            select(Claim).where(Claim.tenant_id == memory.id, Claim.id == second)
        )
        result = reconcile_new_claims(db, memory.id, [new_claim])[0]

    with SessionLocal() as db:
        claims = db.scalars(
            select(Claim).where(
                Claim.tenant_id == memory.id, Claim.id.in_([first, second])
            )
        ).all()
        case = db.scalar(
            select(ConflictCase).where(
                ConflictCase.tenant_id == memory.id,
                ConflictCase.id == result.conflict_case_id,
            )
        )
    assert result.decision.outcome is ReconciliationOutcome.SCOPE_AMBIGUOUS
    assert case.conflict_type == "scope_ambiguity"
    assert {claim.status for claim in claims} == {"pending"}


def test_explicit_global_and_scoped_values_can_conflict(memory):
    episode_id = add_episode(memory.id)
    subject_id = add_entity(memory.id)
    add_claim(memory.id, subject_id, episode_id, object_value="3.12", scope={})
    second = add_claim(
        memory.id,
        subject_id,
        episode_id,
        object_value="3.11",
        scope={"environment": "production"},
    )

    with SessionLocal.begin() as db:
        new_claim = db.scalar(
            select(Claim).where(Claim.tenant_id == memory.id, Claim.id == second)
        )
        result = reconcile_new_claims(db, memory.id, [new_claim])[0]

    assert result.decision.outcome is ReconciliationOutcome.CONFLICT
