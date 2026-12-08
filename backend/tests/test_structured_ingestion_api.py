import uuid

import pytest
from app.api.deps import get_current_tenant
from app.db.session import SessionLocal
from app.main import app
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.outbox import OutboxEvent
from app.models.tenant import Tenant
from fastapi.testclient import TestClient
from sqlalchemy import func, select


@pytest.fixture
def structured_tenant():
    tenant_id = uuid.uuid4()
    tenant = Tenant(
        id=tenant_id,
        name="Structured ingestion test",
        slug=f"structured-{tenant_id.hex}",
    )
    with SessionLocal.begin() as db:
        db.add(tenant)
    previous = app.dependency_overrides.copy()
    app.dependency_overrides[get_current_tenant] = lambda: tenant
    try:
        yield tenant
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous)


def request_payload(key="structured-key"):
    content = "Alice works at Acme as of 2024."
    return {
        "content": content,
        "source_type": "structured_claims",
        "source_ref": "fixture-1",
        "idempotency_key": key,
        "claims": [
            {
                "subject_name": "Alice",
                "subject_type": "person",
                "predicate": "works at",
                "object_value": "Acme",
                "valid_from": "2024-01-01T00:00:00Z",
                "scope": {"environment": "production"},
                "supporting_quote": "Alice works at Acme",
            }
        ],
    }


def test_structured_ingestion_persists_claim_evidence_and_is_idempotent(structured_tenant):
    payload = request_payload()
    with TestClient(app) as client:
        first = client.post("/api/v1/memories/structured", json=payload)
        second = client.post("/api/v1/memories/structured", json=payload)

    assert first.status_code == 201, first.text
    assert first.json()["status"] == "completed"
    assert first.json()["created"] is True
    assert first.json()["replayed"] is False
    assert second.status_code == 201, second.text
    assert second.json()["episode_id"] == first.json()["episode_id"]
    assert second.json()["claim_ids"] == first.json()["claim_ids"]
    assert second.json()["replayed"] is True

    episode_id = uuid.UUID(first.json()["episode_id"])
    with SessionLocal() as db:
        episode = db.scalar(
            select(Episode).where(
                Episode.tenant_id == structured_tenant.id,
                Episode.id == episode_id,
            )
        )
        claims = db.scalars(
            select(Claim).where(
                Claim.tenant_id == structured_tenant.id,
                Claim.id.in_([uuid.UUID(item) for item in first.json()["claim_ids"]]),
            )
        ).all()
        evidence = db.scalars(
            select(Evidence).where(
                Evidence.tenant_id == structured_tenant.id,
                Evidence.episode_id == episode_id,
            )
        ).all()
        completion_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == structured_tenant.id,
                AuditEvent.resource_id == episode_id,
                AuditEvent.action == "episode_extraction_completed",
            )
        )
        structured_count = db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.tenant_id == structured_tenant.id,
                AuditEvent.resource_id == episode_id,
                AuditEvent.action == "structured_memory_ingestion_completed",
            )
        )
        outbox_count = db.scalar(
            select(func.count(OutboxEvent.id)).where(
                OutboxEvent.tenant_id == structured_tenant.id,
                OutboxEvent.aggregate_id == episode_id,
            )
        )

    assert episode.content == payload["content"]
    assert len(claims) == 1
    assert claims[0].predicate == "works_at"
    assert len(evidence) == 1
    assert evidence[0].quote == "Alice works at Acme"
    assert completion_count == 1
    assert structured_count == 1
    assert outbox_count == 0


def test_structured_ingestion_rejects_unsupported_quote_without_persisting(structured_tenant):
    payload = request_payload("unsupported-quote")
    payload["claims"][0]["supporting_quote"] = "Alice has never worked at Acme"
    with TestClient(app) as client:
        response = client.post("/api/v1/memories/structured", json=payload)
    assert response.status_code == 422
    with SessionLocal() as db:
        assert db.scalar(
            select(func.count(Episode.id)).where(
                Episode.tenant_id == structured_tenant.id,
                Episode.idempotency_key == "unsupported-quote",
            )
        ) == 0


def test_structured_ingestion_rejects_idempotency_key_reuse_with_different_claims(
    structured_tenant,
):
    payload = request_payload("different-payload")
    with TestClient(app) as client:
        first = client.post("/api/v1/memories/structured", json=payload)
        changed = request_payload("different-payload")
        changed["claims"][0]["object_value"] = "Contoso"
        response = client.post("/api/v1/memories/structured", json=changed)
    assert first.status_code == 201
    assert response.status_code == 409
