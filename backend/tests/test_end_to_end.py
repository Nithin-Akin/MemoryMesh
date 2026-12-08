import json
import uuid
from datetime import UTC, datetime

from app.api.deps import get_current_tenant
from app.api.routes.extractions import get_claim_extractor
from app.core.config import settings
from app.db.session import SessionLocal
from app.main import app
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.decision import MemoryDecision
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.schemas.memory import MemoryQueryRequest
from app.services.extraction_service import normalize_entity_name
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_retrieval_service import retrieve_memories
from app.services.reconciliation_service import reconcile_new_claims
from fastapi.testclient import TestClient
from sqlalchemy import func, or_, select


class EpisodeAwareFakeExtractor:
    model = "e2e-fake-model"
    provider_name = "fake"

    def __init__(self, results_by_source: dict[str, dict]):
        self.results_by_source = results_by_source

    def extract(self, source_text: str) -> str:
        for marker, result in self.results_by_source.items():
            if marker in source_text:
                return json.dumps(result)
        raise AssertionError("No deterministic extraction result for episode text")


def test_http_ingestion_extraction_evidence_and_reconciliation_end_to_end():
    token = uuid.uuid4().hex
    subject_name = f"E2E Person {token}"
    subject_key = normalize_entity_name(subject_name)
    first_content = f"In production, {subject_name} works at Company A from January through December 2024."
    second_content = f"In production, {subject_name} works at Company B from June 2024 through February 2025."
    first_quote = first_content
    second_quote = second_content
    payloads = {
        "Company A": {
            "claims": [
                {
                    "subject_name": subject_name,
                    "subject_type": "person",
                    "predicate": "works at",
                    "object_value": "Company A",
                    "valid_from": "2024-01-01T00:00:00Z",
                    "valid_to": "2025-01-01T00:00:00Z",
                    "scope": {"environment": "production"},
                    "supporting_quote": first_quote,
                }
            ]
        },
        "Company B": {
            "claims": [
                {
                    "subject_name": subject_name,
                    "subject_type": "person",
                    "predicate": "works at",
                    "object_value": "Company B",
                    "valid_from": "2024-06-01T00:00:00Z",
                    "valid_to": "2025-03-01T00:00:00Z",
                    "scope": {"environment": "production"},
                    "supporting_quote": second_quote,
                }
            ]
        },
    }
    extractor = EpisodeAwareFakeExtractor(payloads)
    previous_overrides = app.dependency_overrides.copy()
    episode_ids = []

    try:
        with TestClient(app) as client:
            for content in (first_content, second_content):
                response = client.post(
                    "/api/v1/ingestions",
                    json={
                        "content": content,
                        "source_type": "user_statement",
                        "idempotency_key": f"e2e-{token}-{len(episode_ids)}",
                    },
                )
                assert response.status_code == 202, response.text
                assert response.json()["created"] is True
                episode_ids.append(uuid.UUID(response.json()["episode_id"]))

            # Keep the configured demo tenant dependency intact; override only the provider.
            app.dependency_overrides[get_claim_extractor] = lambda: extractor
            extraction_responses = [
                client.post(f"/api/v1/ingestions/{episode_id}/extract")
                for episode_id in episode_ids
            ]

        assert [response.status_code for response in extraction_responses] == [200, 200]
        assert [response.json()["status"] for response in extraction_responses] == [
            "completed",
            "completed",
        ]
        assert [response.json()["claim_count"] for response in extraction_responses] == [
            1,
            1,
        ]
        claim_ids = {
            uuid.UUID(claim_id)
            for response in extraction_responses
            for claim_id in response.json()["claim_ids"]
        }

        with SessionLocal() as db:
            tenant = db.scalar(
                select(Tenant).where(
                    Tenant.slug == settings.demo_tenant_slug,
                    Tenant.status == "active",
                )
            )
            assert tenant is not None, "configured active demo tenant must exist"

            episodes = db.scalars(
                select(Episode).where(
                    Episode.tenant_id == tenant.id,
                    Episode.id.in_(episode_ids),
                )
            ).all()
            claims = db.scalars(
                select(Claim).where(
                    Claim.tenant_id == tenant.id,
                    Claim.id.in_(claim_ids),
                )
            ).all()
            evidence = db.scalars(
                select(Evidence)
                .where(
                    Evidence.tenant_id == tenant.id,
                    Evidence.claim_id.in_(claim_ids),
                )
                .order_by(Evidence.episode_id)
            ).all()
            subject = db.scalar(
                select(Entity).where(
                    Entity.tenant_id == tenant.id,
                    Entity.entity_type == "person",
                    Entity.normalized_name == subject_key,
                )
            )
            cases = db.scalars(
                select(ConflictCase).where(
                    ConflictCase.tenant_id == tenant.id,
                    ConflictCase.status == "open",
                    ConflictCase.details["claim_ids"].contains(
                        sorted(str(claim_id) for claim_id in claim_ids)
                    ),
                )
            ).all()
            completion_events = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.action == "episode_extraction_completed",
                    AuditEvent.resource_id.in_(episode_ids),
                )
            ).all()
            pair_events = db.scalars(
                select(AuditEvent).where(
                    AuditEvent.tenant_id == tenant.id,
                    AuditEvent.action == "claim_pair_reconciled",
                    AuditEvent.resource_type == "claim_pair",
                    AuditEvent.event_metadata["claim_ids"].contains(
                        sorted(str(claim_id) for claim_id in claim_ids)
                    ),
                )
            ).all()

            assert {episode.id for episode in episodes} == set(episode_ids)
            assert {episode.content for episode in episodes} == {
                first_content,
                second_content,
            }
            assert len(claims) == 2
            assert subject is not None and subject.name == subject_name
            assert {claim.subject_entity_id for claim in claims} == {subject.id}
            assert {claim.predicate for claim in claims} == {"works_at"}
            assert {claim.object_value for claim in claims} == {"Company A", "Company B"}
            validity_by_company = {
                claim.object_value: (claim.valid_from, claim.valid_to)
                for claim in claims
            }
            assert validity_by_company == {
                "Company A": (
                    datetime(2024, 1, 1, tzinfo=UTC),
                    datetime(2025, 1, 1, tzinfo=UTC),
                ),
                "Company B": (
                    datetime(2024, 6, 1, tzinfo=UTC),
                    datetime(2025, 3, 1, tzinfo=UTC),
                ),
            }
            company_a_start, company_a_end = validity_by_company["Company A"]
            company_b_start, company_b_end = validity_by_company["Company B"]
            assert max(company_a_start, company_b_start) < min(
                company_a_end, company_b_end
            )
            assert {claim.status for claim in claims} == {"disputed"}
            assert len(evidence) == 2
            assert {item.quote for item in evidence} == {first_quote, second_quote}
            assert {item.episode_id for item in evidence} == set(episode_ids)
            assert len(cases) == 1
            associations = set(
                db.execute(
                    select(
                        conflict_case_claims.c.conflict_case_id,
                        conflict_case_claims.c.claim_id,
                    ).where(
                        conflict_case_claims.c.tenant_id == tenant.id,
                        conflict_case_claims.c.conflict_case_id == cases[0].id,
                    )
                ).all()
            )
            assert {claim_id for _case_id, claim_id in associations} == claim_ids
            assert len(associations) == 2
            assert len(completion_events) == 2
            assert {event.resource_id for event in completion_events} == set(episode_ids)
            assert len(pair_events) == 1
            assert set(pair_events[0].event_metadata["claim_ids"]) == {
                str(claim_id) for claim_id in claim_ids
            }
            assert set(pair_events[0].event_metadata["evidence_ids"]) == {
                str(item.id) for item in evidence
            }

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        # The test runner drops its isolated database; history is never row-deleted.


def test_full_memory_workflow_smoke_end_to_end():
    token = uuid.uuid4().hex
    subject_name = f"Full Workflow Person {token}"
    subject_key = normalize_entity_name(subject_name)
    first_content = (
        f"In production, {subject_name} works at Company A from January 2024 through December 2024."
    )
    second_content = (
        f"In production, {subject_name} works at Company B from June 2024 through February 2025."
    )
    first_quote = first_content
    second_quote = second_content
    first_key = f"full-e2e-{token}-first"
    second_key = f"full-e2e-{token}-second"
    review_key = f"full-e2e-{token}-review"
    tenant_b_id = uuid.uuid4()
    tenant_b_slug = f"full-e2e-isolation-{token}"
    episode_ids: set[uuid.UUID] = set()
    claim_ids: set[uuid.UUID] = set()
    conflict_id = None
    previous_overrides = app.dependency_overrides.copy()
    extractor = EpisodeAwareFakeExtractor(
        {
            "Company A": {
                "claims": [
                    {
                        "subject_name": subject_name,
                        "subject_type": "person",
                        "predicate": "works at",
                        "object_value": "Company A",
                        "confidence": 0.96,
                        "valid_from": "2024-01-01T00:00:00Z",
                        "valid_to": "2025-01-01T00:00:00Z",
                        "scope": {"environment": "production"},
                        "supporting_quote": first_quote,
                    }
                ]
            },
            "Company B": {
                "claims": [
                    {
                        "subject_name": subject_name,
                        "subject_type": "person",
                        "predicate": "works at",
                        "object_value": "Company B",
                        "confidence": 0.93,
                        "valid_from": "2024-06-01T00:00:00Z",
                        "valid_to": "2025-03-01T00:00:00Z",
                        "scope": {"environment": "production"},
                        "supporting_quote": second_quote,
                    }
                ]
            },
        }
    )

    try:
        # Preflight is read-only. A collision means no test writes are attempted.
        with SessionLocal() as db:
            demo_tenant = db.scalar(
                select(Tenant).where(
                    Tenant.slug == settings.demo_tenant_slug,
                    Tenant.status == "active",
                )
            )
            assert demo_tenant is not None, "configured active demo tenant is required"
            assert db.scalar(
                select(Entity.id).where(
                    Entity.tenant_id == demo_tenant.id,
                    Entity.entity_type == "person",
                    Entity.normalized_name == subject_key,
                )
            ) is None, "generated test subject must not already exist"
            demo_tenant_id = demo_tenant.id

            assert db.scalar(
                select(Tenant.id).where(
                    or_(Tenant.id == tenant_b_id, Tenant.slug == tenant_b_slug)
                )
            ) is None, "generated isolation tenant must not already exist"

        with SessionLocal.begin() as db:
            db.add(
                Tenant(
                    id=tenant_b_id,
                    name=f"Full workflow isolation {token}",
                    slug=tenant_b_slug,
                )
            )

        app.dependency_overrides[get_claim_extractor] = lambda: extractor
        as_of = datetime(2024, 7, 1, tzinfo=UTC)
        memory_request = MemoryQueryRequest(
            query=f"Where did {subject_name} work?",
            entity_name=subject_name,
            entity_type="person",
            predicate="works at",
            as_of_valid_time=as_of,
            limit=10,
        )

        with TestClient(app) as client:
            print("[A] Ingestion and ingestion idempotency")
            first_ingestion_payload = {
                "content": first_content,
                "source_type": "user_statement",
                "idempotency_key": first_key,
            }
            first_ingestion = client.post(
                "/api/v1/ingestions", json=first_ingestion_payload
            )
            first_replay = client.post(
                "/api/v1/ingestions", json=first_ingestion_payload
            )
            second_ingestion = client.post(
                "/api/v1/ingestions",
                json={
                    "content": second_content,
                    "source_type": "user_statement",
                    "idempotency_key": second_key,
                },
            )
            assert first_ingestion.status_code == 202, first_ingestion.text
            assert first_replay.status_code == 202, first_replay.text
            assert second_ingestion.status_code == 202, second_ingestion.text
            assert first_ingestion.json()["created"] is True
            assert first_replay.json()["created"] is False
            assert first_replay.json()["episode_id"] == first_ingestion.json()["episode_id"]
            assert second_ingestion.json()["created"] is True
            episode_ids.update(
                {
                    uuid.UUID(first_ingestion.json()["episode_id"]),
                    uuid.UUID(second_ingestion.json()["episode_id"]),
                }
            )
            assert len(episode_ids) == 2
            assert first_ingestion.json()["ingestion_id"] == first_ingestion.json()["episode_id"]

            print("[B] Deterministic extraction and persisted evidence")
            first_extraction = client.post(
                f"/api/v1/ingestions/{first_ingestion.json()['episode_id']}/extract"
            )
            second_extraction = client.post(
                f"/api/v1/ingestions/{second_ingestion.json()['episode_id']}/extract"
            )
            extraction_replay = client.post(
                f"/api/v1/ingestions/{first_ingestion.json()['episode_id']}/extract"
            )
            assert first_extraction.status_code == 200, first_extraction.text
            assert second_extraction.status_code == 200, second_extraction.text
            assert extraction_replay.status_code == 200, extraction_replay.text
            assert first_extraction.json()["status"] == "completed"
            assert second_extraction.json()["status"] == "completed"
            assert extraction_replay.json()["status"] == "already_completed"
            assert extraction_replay.json()["claim_ids"] == first_extraction.json()["claim_ids"]
            claim_ids.update(
                uuid.UUID(claim_id)
                for response in (first_extraction, second_extraction)
                for claim_id in response.json()["claim_ids"]
            )
            assert len(claim_ids) == 2

            with SessionLocal() as db:
                episodes = db.scalars(
                    select(Episode).where(
                        Episode.tenant_id == demo_tenant_id,
                        Episode.id.in_(episode_ids),
                    )
                ).all()
                claims = db.scalars(
                    select(Claim).where(
                        Claim.tenant_id == demo_tenant_id,
                        Claim.id.in_(claim_ids),
                    )
                ).all()
                evidence = db.scalars(
                    select(Evidence).where(
                        Evidence.tenant_id == demo_tenant_id,
                        Evidence.claim_id.in_(claim_ids),
                    )
                ).all()
                subject = db.scalar(
                    select(Entity).where(
                        Entity.tenant_id == demo_tenant_id,
                        Entity.entity_type == "person",
                        Entity.normalized_name == subject_key,
                    )
                )
                completion_count = db.scalar(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.tenant_id == demo_tenant_id,
                        AuditEvent.action == "episode_extraction_completed",
                        AuditEvent.resource_id.in_(episode_ids),
                    )
                )
                assert {episode.content for episode in episodes} == {
                    first_content,
                    second_content,
                }
                assert len(episodes) == 2
                assert len(claims) == 2
                assert subject is not None
                assert {claim.subject_entity_id for claim in claims} == {subject.id}
                assert {claim.predicate for claim in claims} == {"works_at"}
                assert {claim.object_value for claim in claims} == {
                    "Company A",
                    "Company B",
                }
                assert {float(claim.confidence) for claim in claims} == {0.96, 0.93}
                assert len(evidence) == 2
                assert {item.quote for item in evidence} == {first_quote, second_quote}
                assert {item.extraction_metadata["provider"] for item in evidence} == {"fake"}
                assert {item.episode_id for item in evidence} == episode_ids
                assert all(item.quote in item_episode.content for item in evidence for item_episode in episodes if item_episode.id == item.episode_id)
                assert completion_count == 2
                validity = {
                    claim.object_value: (claim.valid_from, claim.valid_to)
                    for claim in claims
                }
                assert validity["Company A"] == (
                    datetime(2024, 1, 1, tzinfo=UTC),
                    datetime(2025, 1, 1, tzinfo=UTC),
                )
                assert validity["Company B"] == (
                    datetime(2024, 6, 1, tzinfo=UTC),
                    datetime(2025, 3, 1, tzinfo=UTC),
                )
                assert max(validity["Company A"][0], validity["Company B"][0]) < min(
                    validity["Company A"][1], validity["Company B"][1]
                )

            print("[C] Reconciliation and idempotent effects")
            with SessionLocal.begin() as db:
                claims_for_retry = db.scalars(
                    select(Claim)
                    .where(
                        Claim.tenant_id == demo_tenant_id,
                        Claim.id.in_(claim_ids),
                    )
                    .order_by(Claim.id)
                ).all()
                repeated_reconciliation = reconcile_new_claims(
                    db, demo_tenant_id, [claims_for_retry[0]]
                )
                assert repeated_reconciliation == []
            with SessionLocal() as db:
                claims = db.scalars(
                    select(Claim).where(
                        Claim.tenant_id == demo_tenant_id,
                        Claim.id.in_(claim_ids),
                    )
                ).all()
                pair_events = db.scalars(
                    select(AuditEvent).where(
                        AuditEvent.tenant_id == demo_tenant_id,
                        AuditEvent.action == "claim_pair_reconciled",
                        AuditEvent.resource_type == "claim_pair",
                        AuditEvent.event_metadata["claim_ids"].contains(
                            [str(claim_id) for claim_id in sorted(claim_ids)]
                        ),
                    )
                ).all()
                conflict_cases = db.scalars(
                    select(ConflictCase)
                    .join(
                        conflict_case_claims,
                        conflict_case_claims.c.conflict_case_id == ConflictCase.id,
                    )
                    .where(
                        ConflictCase.tenant_id == demo_tenant_id,
                        conflict_case_claims.c.tenant_id == demo_tenant_id,
                        conflict_case_claims.c.claim_id.in_(claim_ids),
                    )
                    .distinct()
                ).all()
                assert {claim.status for claim in claims} == {"disputed"}
                assert len(pair_events) == 1
                assert pair_events[0].event_metadata["outcome"] == "conflict"
                assert set(pair_events[0].event_metadata["claim_ids"]) == {
                    str(claim_id) for claim_id in claim_ids
                }
                assert set(pair_events[0].event_metadata["evidence_ids"]) == {
                    str(item.id)
                    for item in db.scalars(
                        select(Evidence).where(
                            Evidence.tenant_id == demo_tenant_id,
                            Evidence.claim_id.in_(claim_ids),
                        )
                    ).all()
                }
                assert len(conflict_cases) == 1
                conflict_id = conflict_cases[0].id
                associations = db.execute(
                    select(
                        conflict_case_claims.c.conflict_case_id,
                        conflict_case_claims.c.claim_id,
                    ).where(
                        conflict_case_claims.c.tenant_id == demo_tenant_id,
                        conflict_case_claims.c.conflict_case_id == conflict_id,
                    )
                ).all()
                assert len(associations) == 2
                assert {row.claim_id for row in associations} == claim_ids

            print("[D] Retrieval and answer policy before review")
            query_response = client.post(
                "/api/v1/memories/query",
                json=memory_request.model_dump(mode="json"),
            )
            assert query_response.status_code == 200, query_response.text
            assert query_response.json()["status"] == "QUALIFIED_ANSWER"
            assert {uuid.UUID(item["claim_id"]) for item in query_response.json()["claims"]} == claim_ids
            with SessionLocal() as db:
                before_retrieval = retrieve_memories(
                    db, demo_tenant_id, memory_request
                )
            before_answer = decide_memory_answer(
                memory_request,
                before_retrieval,
                before_retrieval.effective_valid_time,
            )
            assert before_answer.status == "QUALIFIED_ANSWER"
            assert {claim.claim_id for claim in before_answer.claims} == claim_ids
            assert "Company A" in before_answer.answer
            assert "Company B" in before_answer.answer
            assert "Neither value is presented as established fact" in before_answer.answer
            assert "valid [" in before_answer.answer
            assert {item.claim_id for item in before_answer.evidence} == claim_ids

            memory_page = client.get(
                "/api/v1/memories",
                params={"predicate": "works at", "limit": 10},
            )
            assert memory_page.status_code == 200, memory_page.text
            assert {uuid.UUID(item["claim_id"]) for item in memory_page.json()["items"]} >= claim_ids
            memory_detail = client.get(
                f"/api/v1/memories/{next(iter(claim_ids))}"
            )
            assert memory_detail.status_code == 200, memory_detail.text
            assert memory_detail.json()["claim"]["claim_id"] in {
                str(claim_id) for claim_id in claim_ids
            }
            assert memory_detail.json()["evidence"]

            entity_page = client.get(
                "/api/v1/entities",
                params={"name": subject_name, "entity_type": "person"},
            )
            assert entity_page.status_code == 200, entity_page.text
            assert entity_page.json()["total"] == 1
            entity_id = entity_page.json()["items"][0]["entity_id"]
            entity_detail = client.get(f"/api/v1/entities/{entity_id}")
            assert entity_detail.status_code == 200, entity_detail.text
            assert {uuid.UUID(item["claim_id"]) for item in entity_detail.json()["claims"]} == claim_ids
            assert {uuid.UUID(item["claim_id"]) for item in entity_detail.json()["evidence"]} == claim_ids
            entity_timeline = client.get(f"/api/v1/entities/{entity_id}/timeline")
            assert entity_timeline.status_code == 200, entity_timeline.text
            assert entity_timeline.json()["historical_coverage"] == "versioned_records_only"
            assert {uuid.UUID(item["claim_id"]) for item in entity_timeline.json()["items"]} == claim_ids

            print("[E] Conflict inspection and explicit reviewer accept")
            conflict_response = client.get(f"/api/v1/conflicts/{conflict_id}")
            assert conflict_response.status_code == 200, conflict_response.text
            conflict_details = conflict_response.json()
            assert {uuid.UUID(item["claim_id"]) for item in conflict_details["claims"]} == claim_ids
            assert {uuid.UUID(item["claim_id"]) for item in conflict_details["evidence"]} == claim_ids
            company_a_claim = next(
                claim for claim in before_retrieval.claims if claim.object_value == "Company A"
            )
            company_a_evidence = next(
                item
                for item in before_retrieval.evidence
                if item.claim_id == company_a_claim.claim_id
                and item.evidence_type == "supporting"
            )
            decision_payload = {
                "expected_case_version_no": conflict_details["case_version_no"],
                "decision_type": "accept",
                "selected_claim_id": str(company_a_claim.claim_id),
                "rationale": "Smoke test reviewer selected the Company A record.",
                "supporting_evidence_ids": [str(company_a_evidence.evidence_id)],
            }
            decision_headers = {"Idempotency-Key": review_key}
            decision_response = client.post(
                f"/api/v1/conflicts/{conflict_id}/resolve",
                json=decision_payload,
                headers=decision_headers,
            )
            assert decision_response.status_code == 200, decision_response.text
            decision_body = decision_response.json()
            assert decision_body["status"] == "resolved"
            assert decision_body["replayed"] is False
            decision_id = uuid.UUID(decision_body["decision"]["decision_id"])
            decision_audit_id = uuid.UUID(decision_body["decision"]["audit_event_id"])
            assert decision_body["decision"]["selected_claim_id"] == str(company_a_claim.claim_id)

            print("[F] Retrieval and reviewer-attributed answer after review")
            reviewed_query_response = client.post(
                "/api/v1/memories/query",
                json=memory_request.model_dump(mode="json"),
            )
            assert reviewed_query_response.status_code == 200, reviewed_query_response.text
            assert reviewed_query_response.json()["status"] == "QUALIFIED_ANSWER"
            assert str(decision_id) in reviewed_query_response.json()["answer"]
            with SessionLocal() as db:
                after_retrieval = retrieve_memories(
                    db, demo_tenant_id, memory_request
                )
            after_answer = decide_memory_answer(
                memory_request,
                after_retrieval,
                after_retrieval.effective_valid_time,
            )
            assert after_answer.status == "QUALIFIED_ANSWER"
            assert "demo-reviewer (unauthenticated)" in after_answer.answer
            assert "not independent factual verification" in after_answer.answer
            assert str(decision_id) in after_answer.answer
            assert str(decision_audit_id) in after_answer.answer
            assert str(company_a_evidence.evidence_id) in after_answer.answer
            assert "Company A" in after_answer.answer
            assert "Company B" not in after_answer.answer
            assert {claim.claim_id for claim in after_answer.claims} == claim_ids
            assert {item.claim_id for item in after_answer.evidence} == claim_ids
            assert after_answer.conflicts[0].decisions[0].decision_id == decision_id
            assert after_answer.conflicts[0].decisions[0].audit_event_id == decision_audit_id

            print("[G] Decision idempotency and conflict rejection")
            replay = client.post(
                f"/api/v1/conflicts/{conflict_id}/resolve",
                json=decision_payload,
                headers=decision_headers,
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["replayed"] is True
            assert replay.json()["decision"]["decision_id"] == str(decision_id)
            conflicting_payload = {
                **decision_payload,
                "selected_claim_id": str(next(iter(claim_ids - {company_a_claim.claim_id}))),
                "rationale": "Conflicting retry must not replace the original choice.",
            }
            conflicting_retry = client.post(
                f"/api/v1/conflicts/{conflict_id}/resolve",
                json=conflicting_payload,
                headers=decision_headers,
            )
            assert conflicting_retry.status_code == 409, conflicting_retry.text
            with SessionLocal() as db:
                assert db.scalar(
                    select(func.count(MemoryDecision.id)).where(
                        MemoryDecision.tenant_id == demo_tenant_id,
                        MemoryDecision.conflict_case_id == conflict_id,
                    )
                ) == 1
                assert db.scalar(
                    select(func.count(AuditEvent.id)).where(
                        AuditEvent.tenant_id == demo_tenant_id,
                        AuditEvent.action == "conflict_decision_recorded",
                        AuditEvent.resource_id == conflict_id,
                    )
                ) == 1
                persisted_claims = db.scalars(
                    select(Claim).where(
                        Claim.tenant_id == demo_tenant_id,
                        Claim.id.in_(claim_ids),
                    )
                ).all()
                persisted_evidence = db.scalars(
                    select(Evidence).where(
                        Evidence.tenant_id == demo_tenant_id,
                        Evidence.claim_id.in_(claim_ids),
                    )
                ).all()
                assert len(persisted_claims) == 2
                assert len(persisted_evidence) == 2
                assert next(item for item in persisted_claims if item.id == company_a_claim.claim_id).status == "accepted"
                assert next(item for item in persisted_claims if item.id != company_a_claim.claim_id).status == "disputed"

            print("[H] Malformed relevant reconciliation audit integrity")
            malformed_event_id = uuid.uuid4()
            with SessionLocal.begin() as db:
                db.add(
                    AuditEvent(
                        id=malformed_event_id,
                        tenant_id=demo_tenant_id,
                        action="claim_pair_reconciled",
                        resource_type="claim_pair",
                        resource_id=min(claim_ids),
                        description="Malformed pair integrity smoke record.",
                        event_metadata={
                            "outcome": "unresolved",
                            "claim_ids": [str(min(claim_ids))],
                            "evidence_ids": [],
                        },
                    )
                )
            with SessionLocal() as db:
                malformed_retrieval = retrieve_memories(
                    db, demo_tenant_id, memory_request
                )
            malformed_answer = decide_memory_answer(
                memory_request,
                malformed_retrieval,
                malformed_retrieval.effective_valid_time,
            )
            assert malformed_retrieval.completeness.integrity_errors_detected is True
            assert malformed_event_id not in {
                item.audit_event_id for item in malformed_retrieval.reconciliation_outcomes
            }
            assert malformed_answer.status == "ABSTAIN"
            assert "retrieval_incomplete" in malformed_answer.reason

            print("[I] Cross-tenant HTTP and service isolation")
            app.dependency_overrides[get_current_tenant] = lambda: Tenant(
                id=tenant_b_id,
                name=f"Full workflow isolation {token}",
                slug=tenant_b_slug,
            )
            first_episode_id = next(iter(episode_ids))
            assert client.get(f"/api/v1/ingestions/{first_episode_id}").status_code == 404
            assert client.post(f"/api/v1/ingestions/{first_episode_id}/extract").status_code == 404
            assert client.get(f"/api/v1/conflicts/{conflict_id}").status_code == 404
            foreign_decision = client.post(
                f"/api/v1/conflicts/{conflict_id}/resolve",
                json=decision_payload,
                headers={"Idempotency-Key": f"foreign-{review_key}"},
            )
            assert foreign_decision.status_code == 404
            listed = client.get("/api/v1/conflicts?status=resolved")
            assert listed.status_code == 200
            assert listed.json()["total"] == 0
            with SessionLocal() as db:
                isolated_retrieval = retrieve_memories(
                    db, tenant_b_id, memory_request
                )
            assert isolated_retrieval.claims == []
            assert isolated_retrieval.evidence == []
            assert isolated_retrieval.conflicts == []
            print("[done] Full workflow invariants verified")

    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)
        # Historical data is cleaned up only by disposing the isolated test DB.
