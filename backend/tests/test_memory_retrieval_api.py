import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import insert

from app.api.deps import get_current_tenant
from app.db.session import SessionLocal
from app.main import app
from app.models.claim import Claim
from app.models.conflict import ConflictCase, conflict_case_claims
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.services.extraction_service import normalize_entity_name


def test_natural_language_queries_retrieve_through_memory_http_endpoint():
    tenant = Tenant(
        id=uuid.uuid4(),
        name="Natural retrieval endpoint test",
        slug=f"natural-retrieval-{uuid.uuid4().hex}",
    )
    content = (
        "Alex Morgan is leading a customer analytics project at Northstar Labs. "
        "The project uses Python, PostgreSQL and Apache Airflow. The team started "
        "working on the project in September 2025. Alex collaborates with a team "
        "of four engineers."
    )
    expected = {}
    with SessionLocal.begin() as db:
        db.add(tenant)
        db.flush()
        subject = Entity(
            tenant_id=tenant.id,
            name="Alex Morgan",
            normalized_name=normalize_entity_name("Alex Morgan"),
            entity_type="person",
            metadata_json={},
        )
        db.add(subject)
        db.flush()
        episode = Episode(
            tenant_id=tenant.id,
            source="test",
            content=content,
            occurred_at=None,
            metadata_json={},
        )
        db.add(episode)
        db.flush()

        claims = [
            (
                "uses",
                "Python",
                "The project uses Python, PostgreSQL and Apache Airflow.",
            ),
            (
                "uses",
                "PostgreSQL",
                "The project uses Python, PostgreSQL and Apache Airflow.",
            ),
            (
                "uses",
                "Apache Airflow",
                "The project uses Python, PostgreSQL and Apache Airflow.",
            ),
            (
                "project_started_in",
                "September 2025",
                "The team started working on the project in September 2025.",
            ),
            (
                "collaborates_with",
                "a team of four engineers",
                "Alex collaborates with a team of four engineers.",
            ),
        ]
        for predicate, value, quote in claims:
            claim = Claim(
                tenant_id=tenant.id,
                subject_entity_id=subject.id,
                predicate=predicate,
                object_value=value,
                object_data=None,
                object_entity_id=None,
                status="pending",
                confidence=0.8,
                valid_from=None,
                valid_to=None,
            )
            db.add(claim)
            db.flush()
            db.add(
                Evidence(
                    tenant_id=tenant.id,
                    claim_id=claim.id,
                    episode_id=episode.id,
                    evidence_type="supporting",
                    quote=quote,
                    confidence=0.9,
                    extraction_metadata={},
                )
            )
            expected.setdefault(predicate, set()).add(claim.id)

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    client = TestClient(app)
    try:
        scenarios = (
            (
                "What technologies does Alex Morgan's customer analytics project use?",
                expected["uses"],
                {"Python", "PostgreSQL", "Apache Airflow"},
            ),
            (
                "When did Alex Morgan's team start working on the customer analytics project?",
                expected["project_started_in"],
                {"September 2025"},
            ),
            (
                "How many engineers collaborate with Alex Morgan on the project?",
                expected["collaborates_with"],
                {"a team of four engineers"},
            ),
        )
        for question, expected_claim_ids, expected_values in scenarios:
            response = client.post(
                "/api/v1/memories/query", json={"query": question, "limit": 10}
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["status"] == "QUALIFIED_ANSWER"
            assert body["answer"]
            returned_ids = {uuid.UUID(item["claim_id"]) for item in body["claims"]}
            assert expected_claim_ids <= returned_ids
            assert expected_values <= {
                item["object_value"]
                for item in body["claims"]
                if item["object_value"] is not None
            }
            evidence_claim_ids = {
                uuid.UUID(item["claim_id"]) for item in body["evidence"]
            }
            assert expected_claim_ids <= evidence_claim_ids
            assert all(
                item["quote"] in content
                for item in body["evidence"]
                if uuid.UUID(item["claim_id"]) in expected_claim_ids
            )
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def test_employment_queries_with_month_year_return_supported_records():
    tenant = Tenant(
        id=uuid.uuid4(),
        name="Employment query regression",
        slug=f"employment-query-{uuid.uuid4().hex}",
    )
    records = {}
    with SessionLocal.begin() as db:
        db.add(tenant)
        db.flush()

        def entity(name: str, entity_type: str = "organization") -> Entity:
            result = Entity(
                tenant_id=tenant.id,
                name=name,
                normalized_name=normalize_entity_name(name),
                entity_type=entity_type,
                metadata_json={},
            )
            db.add(result)
            db.flush()
            return result

        def add_claim(subject, employer, text, start, end, status):
            episode = Episode(
                tenant_id=tenant.id,
                source="test",
                content=text,
                occurred_at=None,
                metadata_json={},
            )
            db.add(episode)
            db.flush()
            claim = Claim(
                tenant_id=tenant.id,
                subject_entity_id=subject.id,
                predicate="worked_for",
                object_entity_id=employer.id,
                status=status,
                confidence=0.9,
                valid_from=start,
                valid_to=end,
            )
            db.add(claim)
            db.flush()
            evidence = Evidence(
                tenant_id=tenant.id,
                claim_id=claim.id,
                episode_id=episode.id,
                evidence_type="supporting",
                quote=text,
                confidence=0.9,
                extraction_metadata={},
            )
            db.add(evidence)
            db.flush()
            return claim, evidence

        avery = entity("Avery Quinn", "person")
        northstar = entity("Northstar Freight")
        harborline = entity("Harborline Systems")
        avery_a, evidence_a = add_claim(
            avery,
            northstar,
            "Avery Quinn worked for Northstar Freight from January 2024 to January 2025.",
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2025, 1, 1, tzinfo=UTC),
            "disputed",
        )
        avery_b, evidence_b = add_claim(
            avery,
            harborline,
            "Avery Quinn worked for Harborline Systems from June 2024 to March 2025.",
            datetime(2024, 6, 1, tzinfo=UTC),
            datetime(2025, 3, 1, tzinfo=UTC),
            "disputed",
        )
        case = ConflictCase(
            tenant_id=tenant.id,
            conflict_type="value_mismatch",
            description="Overlapping employment records disagree.",
            status="open",
            severity="medium",
            details={},
        )
        db.add(case)
        db.flush()
        db.execute(insert(conflict_case_claims), [
            {"tenant_id": tenant.id, "conflict_case_id": case.id, "claim_id": avery_a.id},
            {"tenant_id": tenant.id, "conflict_case_id": case.id, "claim_id": avery_b.id},
        ])

        morgan = entity("Morgan Vale", "person")
        redgate = entity("Redgate Studio")
        morgan_claim, morgan_evidence = add_claim(
            morgan,
            redgate,
            "Morgan Vale worked for Redgate Studio from January 2022 to January 2023.",
            datetime(2022, 1, 1, tzinfo=UTC),
            datetime(2023, 1, 1, tzinfo=UTC),
            "pending",
        )
        records = {
            "avery_claim_ids": {avery_a.id, avery_b.id},
            "avery_evidence_ids": {evidence_a.id, evidence_b.id},
            "case_id": case.id,
            "morgan_claim_id": morgan_claim.id,
            "morgan_evidence_id": morgan_evidence.id,
        }

    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    client = TestClient(app)
    try:
        avery_response = client.post(
            "/api/v1/memories/query",
            json={"query": "Where did Avery Quinn work in October 2024?", "limit": 10},
        )
        assert avery_response.status_code == 200, avery_response.text
        avery_body = avery_response.json()
        assert avery_body["status"] == "QUALIFIED_ANSWER"
        assert "disagree" in avery_body["answer"].lower()
        assert {uuid.UUID(item["claim_id"]) for item in avery_body["claims"]} == records["avery_claim_ids"]
        assert {uuid.UUID(item["evidence_id"]) for item in avery_body["evidence"]} == records["avery_evidence_ids"]
        assert uuid.UUID(avery_body["conflicts"][0]["conflict_id"]) == records["case_id"]

        morgan_response = client.post(
            "/api/v1/memories/query",
            json={"query": "Where did Morgan Vale work in July 2022?", "limit": 10},
        )
        assert morgan_response.status_code == 200, morgan_response.text
        morgan_body = morgan_response.json()
        assert morgan_body["status"] == "QUALIFIED_ANSWER"
        assert "Redgate Studio" in morgan_body["answer"]
        assert {uuid.UUID(item["claim_id"]) for item in morgan_body["claims"]} == {records["morgan_claim_id"]}
        assert {uuid.UUID(item["evidence_id"]) for item in morgan_body["evidence"]} == {records["morgan_evidence_id"]}
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)
