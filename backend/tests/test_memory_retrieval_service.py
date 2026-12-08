import uuid
from datetime import UTC, datetime
from time import perf_counter
from types import SimpleNamespace

import pytest
from app.db.session import SessionLocal, engine
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.history import TenantHistoryClock
from app.models.tenant import Tenant
from app.schemas.memory import MemoryQueryRequest
from app.services.entity_resolution_service import (
    record_entity_alias,
    resolve_entity_reference,
    verify_entity_alias,
)
from app.services.extraction_service import normalize_entity_name
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_historical_service import retrieve_historical_memories
from app.services.memory_retrieval_service import retrieve_memories
from app.services.reconciliation_policy import normalize_predicate
from app.services.retrieval_query import normalize_retrieval_query
from app.services.versioning_service import stage_claim_version
from sqlalchemy import insert, select, text
from sqlalchemy.orm import Session


@pytest.fixture
def retrieval_data():
    tenant_a_id = uuid.uuid4()
    tenant_b_id = uuid.uuid4()
    tenant_a_slug = f"memory-retrieval-a-{tenant_a_id.hex}"
    tenant_b_slug = f"memory-retrieval-b-{tenant_b_id.hex}"
    ids = SimpleNamespace()

    def entity(db, tenant_id, name, entity_type):
        item = Entity(
            tenant_id=tenant_id,
            name=name,
            normalized_name=normalize_entity_name(name),
            entity_type=entity_type,
            metadata_json={},
        )
        db.add(item)
        db.flush()
        return item

    def episode(db, tenant_id, content):
        item = Episode(
            tenant_id=tenant_id,
            source="test",
            content=content,
            occurred_at=None,
            metadata_json={},
        )
        db.add(item)
        db.flush()
        return item

    def claim(
        db,
        tenant_id,
        subject,
        *,
        predicate="works_at",
        object_value=None,
        object_entity_id=None,
        status="pending",
        valid_from=None,
        valid_to=None,
    ):
        item = Claim(
            tenant_id=tenant_id,
            subject_entity_id=subject.id,
            predicate=predicate,
            object_value=object_value,
            object_entity_id=object_entity_id,
            object_data=None,
            status=status,
            confidence=0.8,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        db.add(item)
        db.flush()
        return item

    def evidence(db, tenant_id, claim_item, episode_item, evidence_type, quote):
        item = Evidence(
            tenant_id=tenant_id,
            claim_id=claim_item.id,
            episode_id=episode_item.id,
            evidence_type=evidence_type,
            quote=quote,
            confidence=0.9,
            extraction_metadata={},
        )
        db.add(item)
        db.flush()
        return item

    with SessionLocal.begin() as db:
        db.add_all(
            [
                Tenant(id=tenant_a_id, name="Retrieval A", slug=tenant_a_slug),
                Tenant(id=tenant_b_id, name="Retrieval B", slug=tenant_b_slug),
            ]
        )
        db.flush()
        alice_a = entity(db, tenant_a_id, "Alice Smith", "person")
        paris = entity(db, tenant_a_id, "Paris", "place")
        entity(db, tenant_a_id, "Jordan", "person")
        entity(db, tenant_a_id, "Jordan", "organization")
        alice_b = entity(db, tenant_b_id, "Alice Smith", "person")

        episode_a = episode(db, tenant_a_id, "Alice works at Acme.")
        episode_b = episode(db, tenant_a_id, "Alice has other records.")
        episode_tenant_b = episode(db, tenant_b_id, "Other tenant Alice record.")

        ids.tenant_a = tenant_a_id
        ids.tenant_b = tenant_b_id
        ids.alice_a = alice_a.id
        ids.alice_b = alice_b.id
        ids.works = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="WORKS   AT",
            object_value="Acme",
            status="accepted",
            valid_from=datetime(2024, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 1, 1, tzinfo=UTC),
        ).id
        evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.works),
            episode_a,
            "supporting",
            "Alice works at Acme.",
        )
        evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.works),
            episode_b,
            "contextual",
            "Acme was mentioned again.",
        )
        ids.lives = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="lives_in",
            object_entity_id=paris.id,
            status="pending",
        ).id
        ids.favorite_blue = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="favorite_color",
            object_value="blue",
        ).id
        ids.favorite_green = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="favorite_color",
            object_value="green",
        ).id
        ids.disputed_a = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="employment record",
            object_value="Company A",
            status="disputed",
            valid_from=datetime(2024, 4, 1, tzinfo=UTC),
            valid_to=datetime(2024, 9, 1, tzinfo=UTC),
        ).id
        ids.disputed_b = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="employment record",
            object_value="Company B",
            status="disputed",
            valid_from=datetime(2024, 6, 1, tzinfo=UTC),
            valid_to=datetime(2024, 12, 1, tzinfo=UTC),
        ).id
        evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.disputed_a),
            episode_a,
            "supporting",
            "Alice worked at Company A.",
        )
        evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.disputed_b),
            episode_b,
            "contradicting",
            "Alice also worked at Company B.",
        )
        ids.audit_pair_a = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="department",
            object_value="Finance",
            valid_from=None,
            valid_to=None,
        ).id
        ids.audit_pair_b = claim(
            db,
            tenant_a_id,
            alice_a,
            predicate="department",
            object_value="Research",
            valid_from=None,
            valid_to=None,
        ).id
        audit_evidence_a = evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.audit_pair_a),
            episode_a,
            "supporting",
            "Alice is in Finance.",
        )
        audit_evidence_b = evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.audit_pair_b),
            episode_b,
            "supporting",
            "Alice is in Research.",
        )
        audit_pair_ids = sorted((ids.audit_pair_a, ids.audit_pair_b))
        ids.audit_unresolved = uuid.uuid4()
        db.add(
            AuditEvent(
                id=ids.audit_unresolved,
                tenant_id=tenant_a_id,
                action="claim_pair_reconciled",
                resource_type="claim_pair",
                resource_id=audit_pair_ids[0],
                description="The interval is unknown.",
                event_metadata={
                    "claim_ids": [str(item) for item in audit_pair_ids],
                    "evidence_ids": [
                        str(audit_evidence_a.id),
                        str(audit_evidence_b.id),
                    ],
                    "outcome": "unresolved",
                    "reason": "A validity boundary is unknown.",
                    "object_comparison": "different",
                    "temporal_comparison": "unknown",
                    "conflict_case_id": None,
                },
            )
        )
        ids.superseded = claim(
            db,
            tenant_a_id,
            alice_a,
            object_value="Legacy Corp",
            status="superseded",
            valid_from=datetime(2022, 1, 1, tzinfo=UTC),
            valid_to=datetime(2023, 1, 1, tzinfo=UTC),
        ).id
        evidence(
            db,
            tenant_a_id,
            db.get(Claim, ids.superseded),
            episode_a,
            "supporting",
            "Alice worked at Legacy Corp.",
        )
        ids.superseded_unknown_from = claim(
            db,
            tenant_a_id,
            alice_a,
            object_value="Unknown Start Corp",
            status="superseded",
            valid_from=None,
            valid_to=datetime(2023, 1, 1, tzinfo=UTC),
        ).id
        ids.superseded_unknown_to = claim(
            db,
            tenant_a_id,
            alice_a,
            object_value="Unknown End Corp",
            status="superseded",
            valid_from=datetime(2022, 1, 1, tzinfo=UTC),
            valid_to=None,
        ).id
        ids.rejected = claim(
            db,
            tenant_a_id,
            alice_a,
            object_value="Rejected Corp",
            status="rejected",
            valid_from=datetime(2024, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 1, 1, tzinfo=UTC),
        ).id

        conflict_a = ConflictCase(
            tenant_id=tenant_a_id,
            conflict_type="value_mismatch",
            description="Overlapping employer claims.",
            status="open",
            severity="medium",
            details={},
        )
        db.add(conflict_a)
        db.flush()
        ids.conflict_a = conflict_a.id
        db.execute(
            conflict_case_claims.insert(),
            [
                {
                    "tenant_id": tenant_a_id,
                    "conflict_case_id": conflict_a.id,
                    "claim_id": claim_id,
                }
                for claim_id in (ids.disputed_a, ids.disputed_b)
            ],
        )

        tenant_b_first = claim(
            db,
            tenant_b_id,
            alice_b,
            object_value="Private Company",
            status="disputed",
            valid_from=datetime(2024, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 1, 1, tzinfo=UTC),
        )
        tenant_b_second = claim(
            db,
            tenant_b_id,
            alice_b,
            object_value="Secret Company",
            status="disputed",
            valid_from=datetime(2024, 1, 1, tzinfo=UTC),
            valid_to=datetime(2025, 1, 1, tzinfo=UTC),
        )
        evidence(
            db,
            tenant_b_id,
            tenant_b_first,
            episode_tenant_b,
            "supporting",
            "Private tenant evidence.",
        )
        conflict_b = ConflictCase(
            tenant_id=tenant_b_id,
            conflict_type="value_mismatch",
            description="Private conflict.",
            status="open",
            severity="high",
            details={},
        )
        db.add(conflict_b)
        db.flush()
        ids.claims_b = {tenant_b_first.id, tenant_b_second.id}
        ids.conflict_b = conflict_b.id
        db.execute(
            conflict_case_claims.insert(),
            [
                {
                    "tenant_id": tenant_b_id,
                    "conflict_case_id": conflict_b.id,
                    "claim_id": claim_item.id,
                }
                for claim_item in (tenant_b_first, tenant_b_second)
            ],
        )

    yield ids


def query(**values):
    return MemoryQueryRequest.model_validate({"query": "memory question", **values})


def test_exact_entity_retrieval_uses_normalized_name(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="  ALICE   SMITH  ", entity_type="person"),
        )

    assert result.entity_ambiguous is False
    assert [match.entity_id for match in result.entity_matches] == [
        retrieval_data.alice_a
    ]
    assert retrieval_data.works in {item.claim_id for item in result.claims}


def test_explicit_scope_query_excludes_proven_disjoint_scope(retrieval_data):
    with SessionLocal.begin() as db:
        production = Claim(
            tenant_id=retrieval_data.tenant_a,
            subject_entity_id=retrieval_data.alice_a,
            predicate="scope_test_fact",
            object_value="production-value",
            status="accepted",
            confidence=0.8,
            scope={"environment": "production"},
            scope_normalization_version="scope-v1",
        )
        staging = Claim(
            tenant_id=retrieval_data.tenant_a,
            subject_entity_id=retrieval_data.alice_a,
            predicate="scope_test_fact",
            object_value="staging-value",
            status="accepted",
            confidence=0.8,
            scope={"environment": "staging"},
            scope_normalization_version="scope-v1",
        )
        db.add_all([production, staging])
        db.flush()
        production_id, staging_id = production.id, staging.id

    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="scope_test_fact",
                scope={"environment": "production"},
            ),
        )

    assert production_id in {item.claim_id for item in result.claims}
    assert staging_id not in {item.claim_id for item in result.claims}


def test_predicate_filter_uses_reconciliation_normalization(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", predicate=" Works   At "),
        )

    assert result.claims
    assert {normalize_predicate(item.predicate) for item in result.claims} == {
        "works_at"
    }
    assert any(item.predicate == "WORKS   AT" for item in result.claims)
    assert retrieval_data.lives not in {item.claim_id for item in result.claims}


def test_keyword_retrieval_matches_entity_and_object_text(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db, retrieval_data.tenant_a, query(query="Where does Alice work at Acme?")
        )

    assert retrieval_data.works in {item.claim_id for item in result.claims}
    assert all(item.claim_id != retrieval_data.rejected for item in result.claims)


def test_verified_alias_is_evidence_backed_and_unverified_alias_is_not_resolved(retrieval_data):
    with SessionLocal.begin() as db:
        claim_item = db.get(Claim, retrieval_data.works)
        source = Episode(
            tenant_id=retrieval_data.tenant_a,
            source="test",
            content="Alice Smith is also known as Ally.",
            occurred_at=None,
            metadata_json={},
        )
        db.add(source)
        db.flush()
        evidence = Evidence(
            tenant_id=retrieval_data.tenant_a,
            claim_id=claim_item.id,
            episode_id=source.id,
            evidence_type="contextual",
            quote=source.content,
            extraction_metadata={},
        )
        db.add(evidence)
        db.flush()
        stage_claim_version(db, claim_item)
        alias = record_entity_alias(
            db,
            retrieval_data.tenant_a,
            retrieval_data.alice_a,
            "Ally",
            "person",
            "reviewer:test",
        )
        alias_id = alias.id
        evidence_id = evidence.id
        alias_revision = db.get(TenantHistoryClock, retrieval_data.tenant_a).revision

    with SessionLocal() as db:
        assert resolve_entity_reference(db, retrieval_data.tenant_a, "Ally").kind == "unresolved"
        assert resolve_entity_reference(db, retrieval_data.tenant_b, "Ally").kind == "unresolved"

    with SessionLocal.begin() as db:
        alias = verify_entity_alias(
            db, retrieval_data.tenant_a, alias_id, evidence_id,
            "reviewer:test", "Source explicitly identifies Ally as Alice Smith.",
        )
        assert alias.status == "verified"
        verified_revision = db.scalar(
            select(TenantHistoryClock.revision).where(
                TenantHistoryClock.tenant_id == retrieval_data.tenant_a
            )
        )

    with SessionLocal() as db:
        resolution = resolve_entity_reference(db, retrieval_data.tenant_a, " Ally ")
        assert resolution.kind == "verified_alias"
        assert [item.id for item in resolution.entities] == [retrieval_data.alice_a]
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Ally", entity_type="person", predicate="works at"),
        )
    assert retrieval_data.works in {item.claim_id for item in result.claims}

    before_verification = MemoryQueryRequest(
        query="Where does Ally work?",
        entity_name="Ally",
        entity_type="person",
        predicate="works at",
        known_as_of_revision=alias_revision,
    )
    after_verification = before_verification.model_copy(
        update={"known_as_of_revision": verified_revision}
    )
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        Session(bind=conn, expire_on_commit=False) as db,
        db.begin(),
    ):
        before = retrieve_historical_memories(
            db, retrieval_data.tenant_a, before_verification
        )
    with (
        engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn,
        Session(bind=conn, expire_on_commit=False) as db,
        db.begin(),
    ):
        after = retrieve_historical_memories(
            db, retrieval_data.tenant_a, after_verification
        )
    assert retrieval_data.works not in {item.claim_id for item in before.claims}
    assert retrieval_data.works in {item.claim_id for item in after.claims}, (
        after.entity_matches, after.entity_ambiguous, after.completeness
    )


def test_natural_language_intent_does_not_use_object_text_as_predicate(retrieval_data):
    with SessionLocal.begin() as db:
        alice = db.get(Entity, retrieval_data.alice_a)
        episode_id = db.scalar(
            select(Episode.id)
            .where(Episode.tenant_id == retrieval_data.tenant_a)
            .order_by(Episode.id)
            .limit(1)
        )
        relevant = Claim(
            tenant_id=retrieval_data.tenant_a,
            subject_entity_id=alice.id,
            predicate="collaborates_with",
            object_value="a team of four engineers",
            status="pending",
        )
        db.add(relevant)
        db.flush()
        db.add(Evidence(
            tenant_id=retrieval_data.tenant_a,
            claim_id=relevant.id,
            episode_id=episode_id,
            evidence_type="supporting",
            quote="Alice collaborates with a team of four engineers.",
            extraction_metadata={},
        ))
        relevant_id = relevant.id
        unrelated = Claim(
            tenant_id=retrieval_data.tenant_a,
            subject_entity_id=alice.id,
            predicate="is_learning",
            object_value="cloud engineering",
            status="accepted",
        )
        db.add(unrelated)
        db.flush()
        db.add(Evidence(
            tenant_id=retrieval_data.tenant_a,
            claim_id=unrelated.id,
            episode_id=episode_id,
            evidence_type="supporting",
            quote="Alice is learning cloud engineering.",
            extraction_metadata={},
        ))

    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(query="How many engineers collaborate with Alice?"),
        )
    assert relevant_id in {item.claim_id for item in result.claims}
    assert all(item.predicate == "collaborates_with" for item in result.claims)


def test_natural_language_retrieval_finds_distributed_fields_and_related_values(
    retrieval_data,
):
    content = (
        "Alex Morgan is leading a customer analytics project at Northstar Labs. "
        "The project uses Python, PostgreSQL and Apache Airflow. The team started "
        "working on the project in September 2025. Alex collaborates with a team "
        "of four engineers."
    )
    with SessionLocal.begin() as db:
        alex = Entity(
            tenant_id=retrieval_data.tenant_a,
            name="Alex Morgan",
            normalized_name=normalize_entity_name("Alex Morgan"),
            entity_type="person",
            metadata_json={},
        )
        db.add(alex)
        db.flush()
        source = Episode(
            tenant_id=retrieval_data.tenant_a,
            source="test",
            content=content,
            occurred_at=None,
            metadata_json={},
        )
        db.add(source)
        db.flush()

        def add_claim(predicate, value, quote):
            claim_item = Claim(
                tenant_id=retrieval_data.tenant_a,
                subject_entity_id=alex.id,
                predicate=predicate,
                object_value=value,
                object_data=None,
                object_entity_id=None,
                status="pending",
                confidence=0.8,
                valid_from=None,
                valid_to=None,
            )
            db.add(claim_item)
            db.flush()
            db.add(
                Evidence(
                    tenant_id=retrieval_data.tenant_a,
                    claim_id=claim_item.id,
                    episode_id=source.id,
                    evidence_type="supporting",
                    quote=quote,
                    confidence=0.9,
                    extraction_metadata={},
                )
            )
            return claim_item.id

        technology_ids = {
            add_claim(
                "uses",
                value,
                "The project uses Python, PostgreSQL and Apache Airflow.",
            )
            for value in ("Python", "PostgreSQL", "Apache Airflow")
        }
        start_id = add_claim(
            "project_started_in",
            "September 2025",
            "The team started working on the project in September 2025.",
        )
        team_id = add_claim(
            "collaborates_with",
            "a team of four engineers",
            "Alex collaborates with a team of four engineers.",
        )

    scenarios = (
        (
            "What technologies does Alex Morgan's customer analytics project use?",
            technology_ids,
        ),
        (
            "When did Alex Morgan's team start working on the customer analytics project?",
            {start_id},
        ),
        (
            "How many engineers collaborate with Alex Morgan on the project?",
            {team_id},
        ),
    )
    for question_text, expected_ids in scenarios:
        request = query(query=question_text, limit=10)
        with SessionLocal() as db:
            result = retrieve_memories(db, retrieval_data.tenant_a, request)
        with SessionLocal() as db:
            repeated = retrieve_memories(db, retrieval_data.tenant_a, request)
        actual_ids = {item.claim_id for item in result.claims}
        assert expected_ids <= actual_ids
        assert result.candidate_count <= 10
        assert expected_ids <= {item.claim_id for item in result.evidence}
        assert result.completeness.is_complete
        assert [item.claim_id for item in result.claims] == [
            item.claim_id for item in repeated.claims
        ]

        if len(expected_ids) == 3:
            response = decide_memory_answer(
                request, result, result.effective_valid_time
            )
            assert response.status == "QUALIFIED_ANSWER"
            assert all(
                value in response.answer
                for value in ("Python", "PostgreSQL", "Apache Airflow")
            )


def test_technology_query_limit_is_explicitly_incomplete(retrieval_data):
    with SessionLocal.begin() as db:
        alex = Entity(
            tenant_id=retrieval_data.tenant_a,
            name="Limit Case Alex",
            normalized_name=normalize_entity_name("Limit Case Alex"),
            entity_type="person",
            metadata_json={},
        )
        db.add(alex)
        db.flush()
        episode_item = Episode(
            tenant_id=retrieval_data.tenant_a,
            source="test",
            content="The project uses Python, PostgreSQL and Apache Airflow.",
            occurred_at=None,
            metadata_json={},
        )
        db.add(episode_item)
        db.flush()
        ids = []
        for value in ("Python", "PostgreSQL", "Apache Airflow"):
            item = Claim(
                tenant_id=retrieval_data.tenant_a,
                subject_entity_id=alex.id,
                predicate="uses",
                object_value=value,
                object_data=None,
                object_entity_id=None,
                status="accepted",
                confidence=0.9,
                valid_from=None,
                valid_to=None,
            )
            db.add(item)
            db.flush()
            ids.append(item.id)
            db.add(
                Evidence(
                    tenant_id=retrieval_data.tenant_a,
                    claim_id=item.id,
                    episode_id=episode_item.id,
                    evidence_type="supporting",
                    quote="The project uses Python, PostgreSQL and Apache Airflow.",
                    confidence=0.9,
                    extraction_metadata={},
                )
            )
    request = query(
        query="Which technologies does Limit Case Alex's project use?", limit=2
    )
    with SessionLocal() as db:
        result = retrieve_memories(db, retrieval_data.tenant_a, request)
    assert len(result.claims) == 2
    assert result.completeness.candidates_truncated is True
    response = decide_memory_answer(request, result, result.effective_valid_time)
    assert response.status == "ABSTAIN"
    assert "retrieval_incomplete" in response.reason


def test_unmatched_query_has_no_candidates(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(query="What is Alex's project budget?"),
        )

    assert result.claims == []
    assert result.evidence == []
    response = decide_memory_answer(
        query(query="What is Alex's project budget?"),
        result,
        result.effective_valid_time,
    )
    assert response.status == "ABSTAIN"
    assert "no_relevant_candidates" in response.reason


def test_query_normalization_expands_concepts_and_preserves_negation():
    normalized = normalize_retrieval_query(
        "Which technologies does Alex's project NOT use?"
    )

    assert normalized.intent == "technology"
    assert "not" in normalized.terms
    assert {"software", "tool", "use"} <= set(normalized.expanded_terms)


def test_retrieval_candidate_cost_stays_bounded_at_1k_10k_and_100k(
    retrieval_data,
):
    target_value = "unique-needle-material"
    with SessionLocal.begin() as db:
        subject = Entity(
            tenant_id=retrieval_data.tenant_a,
            name="Scale Subject",
            normalized_name=normalize_entity_name("Scale Subject"),
            entity_type="person",
            metadata_json={},
        )
        db.add(subject)
        db.flush()
        target = Claim(
            tenant_id=retrieval_data.tenant_a,
            subject_entity_id=subject.id,
            predicate="benchmark_fact",
            object_value=target_value,
            object_data=None,
            object_entity_id=None,
            status="accepted",
            confidence=0.9,
            valid_from=None,
            valid_to=None,
        )
        db.add(target)
        db.flush()
        subject_id = subject.id
        target_id = target.id

    inserted = 1
    timings = []
    request = query(
        query="What is the unique needle material for Scale Subject?", limit=10
    )
    for target_size in (1_000, 10_000, 100_000):
        while inserted < target_size:
            batch_end = min(inserted + 5_000, target_size)
            rows = [
                {
                    "id": uuid.uuid4(),
                    "tenant_id": retrieval_data.tenant_a,
                    "subject_entity_id": subject_id,
                    "predicate": "benchmark_fact",
                    "object_value": f"irrelevant-item-{index}",
                    "object_data": None,
                    "object_entity_id": None,
                    "status": "accepted",
                    "confidence": 0.9,
                }
                for index in range(inserted, batch_end)
            ]
            with SessionLocal.begin() as db:
                db.execute(insert(Claim), rows)
            inserted = batch_end

        with SessionLocal.begin() as db:
            db.execute(text("ANALYZE claims"))
        started = perf_counter()
        with SessionLocal() as db:
            result = retrieve_memories(db, retrieval_data.tenant_a, request)
        elapsed_ms = (perf_counter() - started) * 1000
        timings.append(elapsed_ms)
        assert [item.claim_id for item in result.claims] == [target_id]
        assert result.candidate_count == 1
        assert result.completeness.candidates_truncated is False
        print(f"retrieval_scale claims={target_size} elapsed_ms={elapsed_ms:.2f}")

    assert timings[-1] < 5_000
    assert timings[-1] < max(timings[0] * 25, 500)
    with SessionLocal.begin() as db:
        plan = " ".join(
            row[0]
            for row in db.execute(
                text(
                    "EXPLAIN SELECT id FROM claims WHERE tenant_id = CAST(:tenant AS uuid) "
                    "AND object_value ILIKE :pattern"
                ),
                {
                    "tenant": str(retrieval_data.tenant_a),
                    "pattern": "%unique-needle-material%",
                },
            ).all()
        )
    assert "ix_claims_object_value_trgm" in plan


def test_natural_entity_ambiguity_is_not_resolved_arbitrarily(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(query="Where does Jordan live?"),
        )

    assert result.entity_ambiguous is True
    assert result.claims == []


def test_lexical_channels_remain_tenant_scoped(retrieval_data):
    request = query(query="Where is Alice's private company?")
    with SessionLocal() as db:
        tenant_a_result = retrieve_memories(db, retrieval_data.tenant_a, request)
    with SessionLocal() as db:
        tenant_b_result = retrieve_memories(db, retrieval_data.tenant_b, request)

    assert retrieval_data.claims_b.isdisjoint(
        {item.claim_id for item in tenant_a_result.claims}
    )
    assert all(
        item.object_value != "Private Company" for item in tenant_a_result.claims
    )
    assert any(
        item.object_value == "Private Company" for item in tenant_b_result.claims
    )


def test_temporal_evaluation_follows_candidate_discovery(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="works at",
                as_of_valid_time=datetime(2024, 10, 1, tzinfo=UTC),
            ),
        )

    claim_ids = {item.claim_id for item in result.claims}
    assert retrieval_data.works in claim_ids
    assert retrieval_data.disputed_a not in claim_ids
    assert retrieval_data.disputed_b not in claim_ids

    with SessionLocal() as db:
        at_exclusive_end = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="works at",
                as_of_valid_time=datetime(2025, 1, 1, tzinfo=UTC),
            ),
        )
    assert at_exclusive_end.claims == []
    assert at_exclusive_end.candidate_count == 4
    assert at_exclusive_end.temporal_excluded_count == 4
    end_request = query(
        entity_name="Alice Smith",
        predicate="works at",
        as_of_valid_time=datetime(2025, 1, 1, tzinfo=UTC),
    )
    response = decide_memory_answer(
        end_request, at_exclusive_end, at_exclusive_end.effective_valid_time
    )
    assert response.status == "ABSTAIN"
    assert "no_temporally_eligible_memory" in response.reason


def test_rejected_excluded_pending_accepted_and_disputed_retained(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", entity_type="person"),
        )

    claims_by_id = {item.claim_id: item for item in result.claims}
    assert retrieval_data.rejected not in claims_by_id
    assert claims_by_id[retrieval_data.works].status == "accepted"
    assert claims_by_id[retrieval_data.lives].status == "pending"
    assert claims_by_id[retrieval_data.disputed_a].status == "disputed"
    assert claims_by_id[retrieval_data.disputed_b].status == "disputed"


def test_historical_valid_time_includes_relevant_superseded_claim(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="works_at",
                as_of_valid_time=datetime(2022, 6, 1, tzinfo=UTC),
            ),
        )

    assert [item.claim_id for item in result.claims] == [retrieval_data.superseded]
    assert result.claims[0].status == "superseded"


@pytest.mark.parametrize(
    "claim_ids",
    ["superseded_unknown_from", "superseded_unknown_to"],
)
def test_historical_retrieval_excludes_superseded_claims_with_unknown_boundaries(
    retrieval_data, claim_ids
):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="works_at",
                as_of_valid_time=datetime(2022, 6, 1, tzinfo=UTC),
            ),
        )

    assert getattr(retrieval_data, claim_ids) not in {
        item.claim_id for item in result.claims
    }


def test_expands_all_evidence_records_and_preserves_types(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith"),
        )

    evidence_for_work = [
        item for item in result.evidence if item.claim_id == retrieval_data.works
    ]
    assert len(evidence_for_work) == 2
    assert {item.evidence_type for item in evidence_for_work} == {
        "supporting",
        "contextual",
    }
    assert {item.episode_id for item in evidence_for_work}
    assert all(
        item.quote is not None and item.confidence == 0.9 for item in evidence_for_work
    )


def test_retrieves_associated_conflict_with_both_claim_ids(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", predicate="employment record"),
        )

    conflict = next(
        item
        for item in result.conflicts
        if item.conflict_id == retrieval_data.conflict_a
    )
    assert set(conflict.claim_ids) == {
        retrieval_data.disputed_a,
        retrieval_data.disputed_b,
    }


def test_conflict_expansion_exceeds_initial_limit_and_includes_both_sides_evidence(
    retrieval_data,
):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="employment record",
                limit=1,
            ),
        )

    assert len(result.claims) == 2
    assert {item.claim_id for item in result.claims} == {
        retrieval_data.disputed_a,
        retrieval_data.disputed_b,
    }
    assert {item.claim_id for item in result.evidence} == {
        retrieval_data.disputed_a,
        retrieval_data.disputed_b,
    }
    assert result.expansion_truncated is False


@pytest.mark.parametrize(
    ("as_of", "limit"),
    [
        (datetime(2024, 7, 1, tzinfo=UTC), 2),
        (datetime(2024, 10, 1, tzinfo=UTC), 1),
        (datetime(2024, 5, 1, tzinfo=UTC), 1),
    ],
)
def test_temporal_conflict_expansion_preserves_both_records_and_qualifies(
    retrieval_data, as_of, limit
):
    request = query(
        entity_name="Alice Smith",
        predicate="employment record",
        limit=limit,
        as_of_valid_time=as_of,
    )
    with SessionLocal() as db:
        result = retrieve_memories(db, retrieval_data.tenant_a, request)

    claim_ids = {item.claim_id for item in result.claims}
    assert claim_ids == {retrieval_data.disputed_a, retrieval_data.disputed_b}
    assert {item.claim_id for item in result.evidence} == claim_ids
    response = decide_memory_answer(request, result, result.effective_valid_time)
    assert response.status == "QUALIFIED_ANSWER"
    assert str(retrieval_data.disputed_a) in response.answer
    assert str(retrieval_data.disputed_b) in response.answer
    assert "valid [" in response.answer
    assert "Neither value is presented as established fact" in response.answer


def test_audit_only_unresolved_pair_expands_both_claims_and_evidence(retrieval_data):
    as_of = datetime(2024, 6, 1, tzinfo=UTC)
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                predicate="department",
                limit=1,
                as_of_valid_time=as_of,
            ),
        )

    assert result.effective_valid_time == as_of
    assert result.completeness.candidates_truncated is True
    assert result.completeness.audit_pair_expansion_truncated is False
    assert retrieval_data.audit_unresolved in {
        outcome.audit_event_id for outcome in result.reconciliation_outcomes
    }
    assert {item.claim_id for item in result.claims} == {
        retrieval_data.audit_pair_a,
        retrieval_data.audit_pair_b,
    }
    assert {item.claim_id for item in result.evidence} == {
        retrieval_data.audit_pair_a,
        retrieval_data.audit_pair_b,
    }


def test_retrieval_includes_tenant_scoped_reconciliation_outcome_summaries(
    retrieval_data,
):
    outcomes = [
        "unresolved",
        "incomparable",
        "conflict",
        "duplicate",
        "sequential_change",
    ]
    claim_pair = sorted((retrieval_data.audit_pair_a, retrieval_data.audit_pair_b))
    with SessionLocal.begin() as db:
        for outcome in outcomes:
            db.add(
                AuditEvent(
                    tenant_id=retrieval_data.tenant_a,
                    action="claim_pair_reconciled",
                    resource_type="claim_pair",
                    resource_id=claim_pair[0],
                    event_metadata={
                        "outcome": outcome,
                        "claim_ids": [str(item) for item in claim_pair],
                        "evidence_ids": [],
                    },
                )
            )
        db.add(
            AuditEvent(
                tenant_id=retrieval_data.tenant_b,
                action="claim_pair_reconciled",
                resource_type="claim_pair",
                resource_id=min(retrieval_data.claims_b),
                event_metadata={
                    "outcome": "unresolved",
                    "claim_ids": [
                        str(item) for item in sorted(retrieval_data.claims_b)
                    ],
                    "evidence_ids": [],
                },
            )
        )

    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", predicate="department"),
        )

    assert {item.outcome for item in result.reconciliation_outcomes} >= set(outcomes)
    assert len(result.reconciliation_outcomes) == len(outcomes) + 1
    assert result.completeness.integrity_errors_detected is False


@pytest.mark.parametrize(
    "pair_kind",
    [
        "one",
        "zero",
        "duplicate",
        "more_than_two",
        "malformed_uuid",
        "noncanonical_resource",
        "missing_claim",
        "cross_tenant",
        "different_subject",
        "different_predicate",
    ],
)
def test_malformed_reconciliation_audit_pairs_mark_retrieval_incomplete(
    retrieval_data, pair_kind
):
    with SessionLocal.begin() as db:
        base_pair = sorted((retrieval_data.audit_pair_a, retrieval_data.audit_pair_b))
        resource_id = retrieval_data.works
        if pair_kind in {
            "noncanonical_resource",
            "different_subject",
            "different_predicate",
        }:
            extra_subject = None
            if pair_kind == "different_subject":
                extra_subject = Entity(
                    tenant_id=retrieval_data.tenant_a,
                    name=f"Other Subject {uuid.uuid4()}",
                    normalized_name=f"other subject {uuid.uuid4()}",
                    entity_type="person",
                    metadata_json={},
                )
                db.add(extra_subject)
                db.flush()
            if pair_kind in {
                "noncanonical_resource",
                "different_subject",
                "different_predicate",
            }:
                source = db.get(Entity, retrieval_data.alice_a)
                altered = Claim(
                    tenant_id=retrieval_data.tenant_a,
                    subject_entity_id=(
                        extra_subject.id if extra_subject else source.id
                    ),
                    predicate=(
                        "department"
                        if pair_kind == "different_predicate"
                        else "WORKS AT"
                    ),
                    object_value="test value",
                    object_data=None,
                    status="pending",
                    confidence=0.8,
                )
                db.add(altered)
                db.flush()
                base_pair = sorted((retrieval_data.works, altered.id))
        if pair_kind == "one":
            raw_ids = [str(base_pair[0])]
        elif pair_kind == "zero":
            raw_ids = []
        elif pair_kind == "duplicate":
            raw_ids = [str(base_pair[0]), str(base_pair[0])]
        elif pair_kind == "more_than_two":
            raw_ids = [
                str(retrieval_data.audit_pair_a),
                str(retrieval_data.audit_pair_b),
                str(retrieval_data.works),
            ]
        elif pair_kind == "malformed_uuid":
            raw_ids = ["not-a-uuid", str(base_pair[1])]
        elif pair_kind == "missing_claim":
            raw_ids = [str(base_pair[0]), str(uuid.uuid4())]
        elif pair_kind == "cross_tenant":
            raw_ids = [
                str(retrieval_data.audit_pair_a),
                str(min(retrieval_data.claims_b)),
            ]
        else:
            raw_ids = [str(item) for item in base_pair]
        if pair_kind in {"different_subject", "different_predicate"}:
            resource_id = min(base_pair)
        elif pair_kind == "noncanonical_resource":
            resource_id = max(base_pair)
        event = AuditEvent(
            tenant_id=retrieval_data.tenant_a,
            action="claim_pair_reconciled",
            resource_type="claim_pair",
            resource_id=resource_id,
            event_metadata={
                "outcome": "unresolved",
                "claim_ids": raw_ids,
                "evidence_ids": [],
            },
        )
        db.add(event)

    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", predicate="works at"),
        )

    assert result.completeness.integrity_errors_detected is True
    assert event.id not in {
        outcome.audit_event_id for outcome in result.reconciliation_outcomes
    }


def test_unmatched_keyword_query_returns_no_candidates(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db, retrieval_data.tenant_a, query(query="zorbax marzipan")
        )

    assert result.claims == []
    assert result.evidence == []
    assert result.conflicts == []


def test_ambiguous_entity_is_reported_without_selecting_claims(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db, retrieval_data.tenant_a, query(entity_name="Jordan")
        )

    assert result.entity_ambiguous is True
    assert {match.entity_type for match in result.entity_matches} == {
        "person",
        "organization",
    }
    assert result.claims == []


def test_tenant_isolation_covers_claims_entities_evidence_and_conflicts(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", entity_type="person"),
        )

    assert all(item.claim_id not in retrieval_data.claims_b for item in result.claims)
    assert all(item.claim_id not in retrieval_data.claims_b for item in result.evidence)
    assert retrieval_data.conflict_b not in {
        item.conflict_id for item in result.conflicts
    }
    assert result.entity_matches[0].entity_id == retrieval_data.alice_a
    assert result.entity_matches[0].entity_id != retrieval_data.alice_b


def test_results_have_deterministic_order_and_respect_limit(retrieval_data):
    with SessionLocal() as db:
        complete = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                entity_type="person",
                predicate="favorite_color",
                limit=50,
            ),
        )
        limited = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(
                entity_name="Alice Smith",
                entity_type="person",
                predicate="favorite_color",
                limit=1,
            ),
        )

    ordered_ids = [item.claim_id for item in complete.claims]
    assert ordered_ids == sorted(ordered_ids)
    assert [item.claim_id for item in limited.claims] == ordered_ids[:1]


def test_claim_without_supporting_evidence_is_identified(retrieval_data):
    with SessionLocal() as db:
        result = retrieve_memories(
            db,
            retrieval_data.tenant_a,
            query(entity_name="Alice Smith", predicate="lives_in"),
        )

    assert [item.claim_id for item in result.claims] == [retrieval_data.lives]
    assert result.evidence == []
    assert result.unsupported_claim_ids == [retrieval_data.lives]
